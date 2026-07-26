"""Fast validation of the harness BEFORE trusting it on real data.

Run from the lean_harness/ directory, after setup_lean.sh:
    export LEANHARNESS_PROJECT_DIR=$LEANHARNESS_SCRATCH/leanproj
    python smoke_test.py

Stage A (no Mathlib, ~seconds): REPL protocol + correct/incorrect detection.
Stage B (Mathlib, ~1-3 min for the one-time import): warm-import path + `sorry` rejection.

Exits nonzero if any case behaves wrong, so it can gate a pipeline.
"""
import sys

from harness import LeanReplWorker, project_dir_from_env

PASS, FAIL = "PASS", "FAIL"
failures = 0


def expect(name, got_ok, want_ok, extra=""):
    global failures
    tag = PASS if got_ok == want_ok else FAIL
    if tag == FAIL:
        failures += 1
    print(f"  [{tag}] {name}: ok={got_ok} (want {want_ok}) {extra}")


def main():
    proj = project_dir_from_env()
    print(f"project: {proj}\n")

    # ---- Stage A: no Mathlib (fast) ----
    print("Stage A -- REPL protocol, no Mathlib:")
    with LeanReplWorker(proj, import_cmd=None, timeout=60) as w:
        r = w.check("theorem t_true : 1 + 1 = 2 := by rfl")
        expect("true theorem type-checks", r.ok, True, f"[{r.status} {r.elapsed:.2f}s]")
        r = w.check("theorem t_false : 1 + 1 = 3 := by rfl")
        expect("false theorem rejected", r.ok, False, f"[{r.status}]")

    # ---- Stage B: Mathlib import + sorry rejection ----
    print("\nStage B -- Mathlib import (one-time, slow) + sorry rejection:")
    with LeanReplWorker(proj, import_cmd="import Mathlib", timeout=120, import_timeout=1800) as w:
        print(f"  (Mathlib imported, env={w.env})")
        r = w.check("theorem t_simp (n : Nat) : n + 0 = n := by simp")
        expect("Mathlib theorem type-checks", r.ok, True, f"[{r.status} {r.elapsed:.2f}s]")
        r = w.check("theorem t_sorry : (2 : Nat) + 2 = 4 := by sorry")
        expect("sorry is rejected (TC=false)", r.ok, False,
               f"[has_sorry={r.has_sorry} status={r.status}]")

    print()
    if failures:
        print(f"SMOKE TEST FAILED: {failures} case(s) wrong")
        sys.exit(1)
    print("SMOKE TEST PASSED -- harness core is working; safe to run real evals.")


if __name__ == "__main__":
    main()
