"""High-level type-check API over LeanReplWorker.

  * build_snippet  -- assemble header+statement+proof, dropping `import` lines
                      (Mathlib is already imported in each worker's env).
  * check_one      -- one item through one worker.
  * check_batch    -- N persistent workers (each its own REPL) pulling from a queue,
                      results streamed to a resumable JSONL file.

This is the TC engine. The SC (semantic-correctness) checker reuses the SAME engine on
a generated `T_gen <-> T_gold` proof -- added in the next increment.
"""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import re
import time
from collections import Counter
from pathlib import Path
from queue import Empty as QueueEmpty
from typing import Iterable, List, Optional

from .repl_worker import LeanReplWorker

_IMPORT_RE = re.compile(r"^\s*import\s+")


def strip_imports(header: str) -> str:
    """Drop `import ...` lines (Mathlib is imported once in the worker env); keep open/set_option."""
    return "\n".join(l for l in header.splitlines() if not _IMPORT_RE.match(l))


def build_snippet(header: str, statement: str, proof: str) -> str:
    parts = [strip_imports(header).strip(), statement.strip(), proof.strip()]
    return "\n".join(p for p in parts if p)


def _item_id(item: dict):
    return item.get("id") or item.get("name")


def project_dir_from_env() -> str:
    pd = os.environ.get("LEANHARNESS_PROJECT_DIR")
    if not pd:
        raise SystemExit("Set LEANHARNESS_PROJECT_DIR to the lake project dir (see setup_lean.sh).")
    return pd


# ---------------- single ----------------
def check_one(worker: LeanReplWorker, item: dict) -> dict:
    code = build_snippet(item.get("header", ""),
                         item.get("formal_statement", ""),
                         item.get("formal_proof", ""))
    res = worker.check(code)
    return {"id": _item_id(item), **res.to_dict()}


# ---------------- parallel batch ----------------
def _proc_main(project_dir, timeout, in_q, out_q):
    worker = LeanReplWorker(project_dir, timeout=timeout)
    try:
        worker.start()
    except Exception as e:
        out_q.put({"_fatal": f"worker start failed: {e}"})
        return
    while True:
        item = in_q.get()
        if item is None:
            break
        try:
            out_q.put(check_one(worker, item))
        except Exception as e:                      # never let one item kill the worker
            out_q.put({"id": _item_id(item), "status": "error", "ok": False, "detail": str(e)})
    worker.close()


def check_batch(items: Iterable[dict], project_dir: Optional[str] = None,
                n_workers: Optional[int] = None, timeout: float = 300.0,
                out_jsonl: Optional[str] = None, resume: bool = True) -> List[dict]:
    """Run all items through N persistent REPL workers. Resumable via out_jsonl."""
    project_dir = project_dir or project_dir_from_env()
    n_workers = int(n_workers or os.environ.get("LEANHARNESS_WORKERS", 4))
    items = list(items)

    done = set()
    if out_jsonl and resume and Path(out_jsonl).exists():
        with open(out_jsonl) as f:
            for line in f:
                try:
                    done.add(json.loads(line)["id"])
                except Exception:
                    pass
    todo = [it for it in items if _item_id(it) not in done]
    if done:
        print(f"resume: {len(done)} already done, {len(todo)} to go", flush=True)
    if not todo:
        return []

    ctx = mp.get_context("spawn")
    in_q, out_q = ctx.Queue(), ctx.Queue()
    for it in todo:
        in_q.put(it)
    for _ in range(n_workers):
        in_q.put(None)
    procs = [ctx.Process(target=_proc_main, args=(project_dir, timeout, in_q, out_q))
             for _ in range(n_workers)]
    for p in procs:
        p.start()

    results: List[dict] = []
    writer = open(out_jsonl, "a") if out_jsonl else None
    remaining, fatal, t0 = len(todo), 0, time.time()
    while remaining > 0:
        try:
            rec = out_q.get(timeout=timeout * 2 + 120)
        except QueueEmpty:
            if not any(p.is_alive() for p in procs):
                print(f"WARN: workers exited early; {remaining} items unprocessed", flush=True)
                break
            continue
        if "_fatal" in rec:
            fatal += 1
            if fatal >= n_workers:
                if writer:
                    writer.close()
                raise RuntimeError("all workers failed to start: " + rec["_fatal"])
            continue
        results.append(rec)
        if writer:
            writer.write(json.dumps(rec) + "\n")
            writer.flush()
        remaining -= 1
        if len(results) % 10 == 0:
            print(f"[{len(results)}/{len(todo)}] {time.time()-t0:.0f}s", flush=True)

    if writer:
        writer.close()
    for p in procs:
        p.join(timeout=10)
        if p.is_alive():
            p.terminate()
    return results


def summarize(results: List[dict]) -> dict:
    n = len(results)
    tc = sum(1 for r in results if r.get("ok"))
    return {
        "n": n,
        "tc_pass": tc,
        "tc_pct": round(100 * tc / n, 2) if n else 0.0,
        "by_status": dict(Counter(r.get("status") for r in results)),
    }
