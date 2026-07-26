# Lean verification harness (ProofBridge diffusion project)

A reliable, parallel, version-pinned Lean+Mathlib type-checking service for evaluating
autoformalization outputs at scale. This is the project's first build — the measurement
instrument the whole experiment depends on (TC now; SC and the repair loop reuse the same
engine, added next).

It replaces ProofBridge's `LEAN_interaction/checkLEAN.py`, which is single-threaded, has its
timeouts commented out, shares one hardcoded scratch dir (no isolation), and re-runs
`lake build` per candidate. See `../SC_metric_and_repair_spec.md` for what SC/repair must do.

## Status
- **v1 (this increment):** Lean setup, a persistent warm-REPL worker (Mathlib imported once,
  real timeouts, crash recovery), a resumable parallel batch runner (`check_batch`), and a
  smoke test. **Untested on Hyak** — the smoke test is how you validate it there.
- **Next increment:** gold-proof shakedown on miniF2F/NuminaMath, the SC bidirectional-equivalence
  checker, and a SLURM array job for the full eval set.

## Layout
```
lean_harness/
  setup_lean.sh        # install elan+Lean 4.15.0 + Mathlib cache + REPL in $LEANHARNESS_SCRATCH
  smoke_test.py        # fast correctness check of the worker (run this first)
  harness/
    repl_worker.py     # LeanReplWorker: one persistent `lake exe repl`, timeout + restart
    checker.py         # build_snippet, check_one, check_batch (parallel + resumable JSONL)
    __init__.py
```

## Setup on Hyak (CPU-only — no GPU)
The harness type-checks proofs; it needs **no GPU**. Use a normal compute node or the free
`ckpt` partition. The Lean toolchain + Mathlib cache are a few GB — install them on **scratch**,
not HOME (HOME has a small quota).

```bash
# 1. pick a scratch location with several GB free (EDIT the group)
export LEANHARNESS_SCRATCH=/gscratch/<your-group>/$USER/leanharness

# 2. on an interactive compute node (the build needs CPU + network), one-time, ~20-40 min:
#    salloc -A <account> -p ckpt -c 8 --mem=32G --time=2:00:00     # example; use your alloc
bash setup_lean.sh

# 3. point the harness at the built project (also put these in your sbatch scripts)
export ELAN_HOME=$LEANHARNESS_SCRATCH/elan
export PATH=$ELAN_HOME/bin:$PATH
export LEANHARNESS_PROJECT_DIR=$LEANHARNESS_SCRATCH/leanproj

# 4. VALIDATE before trusting it
cd lean_harness && python smoke_test.py
```
`smoke_test.py` must print `SMOKE TEST PASSED`. It checks: a true theorem passes, a false one is
rejected, a Mathlib theorem passes, and — critically for TC — a `sorry` proof is rejected.

## Using it from Python
```python
from harness import check_batch, summarize
items = [
    {"id": "ex1", "header": "import Mathlib\nopen Nat",
     "formal_statement": "theorem ex1 (n : Nat) : n + 0 = n := by",
     "formal_proof": "  simp"},
]
results = check_batch(items, n_workers=8, timeout=300,
                      out_jsonl="results.jsonl", resume=True)
print(summarize(results))   # {'n':1,'tc_pass':1,'tc_pct':100.0,'by_status':{'ok':1}}
```
`check_batch` spawns N persistent workers (each its own REPL with Mathlib pre-imported), streams
results to `results.jsonl`, and **resumes** by skipping ids already in that file — so a preempted
`ckpt` job loses nothing. `header` `import` lines are dropped automatically (Mathlib lives in the
worker env); `open`/`set_option` lines are kept.

## Config (env vars)
| var | meaning |
|---|---|
| `LEANHARNESS_SCRATCH` | base scratch dir for elan + the lake project |
| `LEANHARNESS_PROJECT_DIR` | the built lake project (`$LEANHARNESS_SCRATCH/leanproj`) |
| `LEANHARNESS_WORKERS` | default worker count for `check_batch` |
| `LEAN_VERSION` / `MATHLIB_REV` / `REPL_REV` | version pins (default to v4.15.0 set) |

## Pins (must stay consistent — Lean is not backward-compatible)
- Lean `v4.15.0`, Mathlib `v4.15.0`, REPL commit `21966799…` (from ProofBridge's checkLEAN.py).

## Known v1 limitations (to harden next)
- If *some* (not all) workers fail to start, the batch warns and stops rather than rebalancing —
  fine in practice (a toolchain problem fails all workers). Validate with the smoke test first.
- The one-time Mathlib import per worker costs ~1-3 min; with many short jobs, keep workers
  long-lived (one `check_batch` over many items) rather than many tiny invocations.
