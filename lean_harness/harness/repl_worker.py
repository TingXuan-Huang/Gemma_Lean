"""Persistent Lean REPL worker for fast, isolated, robust type-checking.

This fixes the defects in ProofBridge's LEAN_interaction/checkLEAN.py:
  * imports Mathlib ONCE per worker and reuses the environment via the REPL's
    `env` mechanism -- no per-candidate `lake build` (orders of magnitude faster).
  * real wall-clock timeouts (checkLEAN.py defined TIMEOUT_SECS but left the
    `timeout=` argument commented out, so a hung proof blocked forever).
  * detects a dead / hung REPL and kills the whole process group, then restarts
    lazily on the next call (crash recovery).
  * returns a structured CheckResult instead of stringly-typed output.

Protocol (leanprover-community/repl): we write a JSON object on stdin terminated
by a blank line; the REPL writes a JSON object on stdout (possibly multi-line)
terminated by a blank line. The first command `{"cmd": "import Mathlib"}` returns
an environment id; subsequent commands pass `{"cmd": code, "env": <id>}` to reuse it.
"""
from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional


@dataclass
class CheckResult:
    status: str                       # ok | type_error | timeout | repl_crash | parse_error
    ok: bool                          # True iff type-correct AND no `sorry`
    has_sorry: bool = False
    errors: List[dict] = field(default_factory=list)
    elapsed: float = 0.0
    detail: str = ""
    raw: Optional[dict] = None        # full REPL response, for debugging

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "ok": self.ok,
            "has_sorry": self.has_sorry,
            "n_errors": len(self.errors),
            "elapsed": round(self.elapsed, 3),
            "errors": self.errors[:5],
            "detail": self.detail,
        }


class LeanReplWorker:
    """One long-lived `lake exe repl` process with Mathlib pre-imported."""

    def __init__(self, project_dir, import_cmd: Optional[str] = "import Mathlib",
                 timeout: float = 300.0, import_timeout: float = 1800.0,
                 repl_cmd: Optional[list] = None):
        self.project_dir = Path(project_dir)
        self.import_cmd = import_cmd          # set None to skip the Mathlib import (fast smoke tests)
        self.timeout = float(timeout)
        self.import_timeout = float(import_timeout)
        self.repl_cmd = repl_cmd or ["lake", "exe", "repl"]
        self.proc: Optional[subprocess.Popen] = None
        self._q: Optional[queue.Queue] = None
        self.env: Optional[int] = None       # the Mathlib-imported environment id

    # ---------------- process lifecycle ----------------
    def start(self):
        """Spawn the REPL and (optionally) import Mathlib once. Raises on import failure."""
        self._kill()
        self.proc = subprocess.Popen(
            self.repl_cmd, cwd=str(self.project_dir),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, start_new_session=True,   # own process group -> killable as a unit
        )
        self._q = queue.Queue()
        threading.Thread(target=self._pump, args=(self.proc.stdout, self._q), daemon=True).start()
        threading.Thread(target=self._drain, args=(self.proc.stderr,), daemon=True).start()
        if self.import_cmd:
            resp = self._exchange({"cmd": self.import_cmd}, self.import_timeout)
            self.env = resp.get("env", 0)
            errs = [m for m in resp.get("messages", []) if m.get("severity") == "error"]
            if errs:
                raise RuntimeError(f"Mathlib import failed: {errs[:2]}")

    @staticmethod
    def _pump(stream, q):
        try:
            for line in stream:
                q.put(line.rstrip("\n"))
        except Exception:
            pass
        finally:
            q.put(None)                       # EOF sentinel

    @staticmethod
    def _drain(stream):
        try:
            for _ in stream:
                pass
        except Exception:
            pass

    def _alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _kill(self):
        if self.proc is None:
            return
        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            pass
        self.proc = None
        self.env = None

    def close(self):
        self._kill()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------------- io ----------------
    def _send(self, obj: dict):
        self.proc.stdin.write(json.dumps(obj) + "\n\n")
        self.proc.stdin.flush()

    def _read_response(self, timeout: float) -> dict:
        """Accumulate stdout lines into one JSON object. Robust to single- or multi-line framing."""
        deadline = time.time() + timeout
        buf: List[str] = []
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError()
            try:
                line = self._q.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError()
            if line is None:
                raise EOFError("REPL stdout closed")
            if not buf and not line.lstrip().startswith("{"):
                continue                       # skip any banner / blank lines before the JSON
            buf.append(line)
            try:
                return json.loads("\n".join(buf))   # opportunistic parse: returns as soon as complete
            except json.JSONDecodeError:
                continue

    def _exchange(self, obj: dict, timeout: float) -> dict:
        self._send(obj)
        return self._read_response(timeout)

    # ---------------- public API ----------------
    def check(self, code: str, timeout: Optional[float] = None) -> CheckResult:
        """Type-check a Lean snippet (Mathlib already imported in the env). Never raises."""
        t = self.timeout if timeout is None else float(timeout)
        start = time.time()
        if not self._alive():
            try:
                self.start()
            except Exception as e:
                return CheckResult("repl_crash", False, elapsed=time.time() - start,
                                   detail=f"start failed: {e}")
        payload = {"cmd": code}
        if self.env is not None:
            payload["env"] = self.env
        try:
            resp = self._exchange(payload, t)
        except TimeoutError:
            self._kill()
            return CheckResult("timeout", False, elapsed=time.time() - start, detail=f"exceeded {t}s")
        except (EOFError, BrokenPipeError, OSError) as e:
            self._kill()
            return CheckResult("repl_crash", False, elapsed=time.time() - start,
                               detail=f"{type(e).__name__}: {e}")
        except json.JSONDecodeError as e:
            self._kill()
            return CheckResult("parse_error", False, elapsed=time.time() - start, detail=str(e))
        return self._interpret(resp, time.time() - start)

    @staticmethod
    def _interpret(resp: dict, elapsed: float) -> CheckResult:
        msgs = resp.get("messages", []) or []
        errors = [m for m in msgs if m.get("severity") == "error"]
        sorries = resp.get("sorries", []) or []
        has_sorry = bool(sorries) or any("sorry" in (m.get("data", "") or "") for m in msgs)
        ok = (not errors) and (not has_sorry)       # TC requires no errors AND no sorry
        return CheckResult("ok" if ok else "type_error", ok,
                           has_sorry=has_sorry, errors=errors, elapsed=elapsed, raw=resp)
