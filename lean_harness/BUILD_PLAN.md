# BUILD PLAN: Lean+Mathlib Verification Harness for the DiffusionGemma vs Gemma Autoformalization Study (UW Hyak / Klone)

## MISSION

You are building and validating a CPU-only Lean 4 + Mathlib **verification harness** on the UW Hyak (Klone) SLURM cluster. This harness is a measurement instrument: it (1) type-checks (TC) generated Lean 4 code by running it through a persistent Lean REPL with Mathlib pre-imported, and (2) scores semantic correctness (SC) by kernel-checking a generated `T_gen <-> T_gold` equivalence proof. Downstream, this instrument will compare a diffusion language model's autoformalizations against an autoregressive twin's inside the ProofBridge pipeline — but THAT is not your job. Your job is to land a trustworthy, resumable, SLURM-shardable harness: fix the known bugs in the v1 code and add three new components (a gold-proof shakedown, an SC equivalence checker, a SLURM array job). Work step by step; **validate each step's acceptance test before moving to the next.**

You are a context-free agent. Everything you need is in this document. Where a value is genuinely unknown (account, partition, group, a missing input file), **STOP and ASK** — do not guess.

---

## VARIABLES YOU MUST FILL IN FIRST

Run `hyakalloc` (on the login node — it is lightweight) and read these off its output. Fill them in here BEFORE doing anything else, and use the **same spelling everywhere** in this document:

| Variable     | Where it comes from                                  | Used in                                  |
|--------------|------------------------------------------------------|------------------------------------------|
| `GROUP`      | the **Account** column of `hyakalloc`                | `/gscratch/<GROUP>/...` paths AND `-A`   |
| `PARTITION`  | a **Partition** from `hyakalloc` (e.g. a lab partition, or `ckpt-all`) | `salloc -p`, sbatch `-p`     |
| `UWNETID`    | your UW NetID                                          | rsync target; equals `$USER` on Klone     |

**On Klone these identities hold and you must rely on them:** `ACCOUNT == GROUP` (the SLURM account string is your group name), and `$USER == UWNETID`. There is no separate `<ACCOUNT>` value to discover — wherever this document or a script says `<ACCOUNT>`, substitute `GROUP`.

**Example `hyakalloc` output shape** (yours will differ):

```
Account     Partition      Allocated/Total CPUs   ...
mylab       compute        40/200
mylab       ckpt-all       (checkpoint/free)
```

Here `GROUP=mylab`. Pick a non-preemptible lab partition for the **one-time build** if you have one (Step 1); `ckpt-all` is free but preemptible and is fine for the SLURM array (Step 5, which is resumable). **If `hyakalloc` is empty, shows no account, or you cannot tell which partition to use, STOP and ASK the user.** Never paste `ckpt-all` as a group/account — `ckpt-all` is a partition only.

**Machine-checkable guard (run before any `salloc`/`sbatch`):** grep your scripts for unresolved placeholders and refuse to submit if any remain:

```bash
! grep -RnE '<GROUP>|<ACCOUNT>|<PARTITION>|<UWNETID>|<group>|<proofbridge-owner>' \
    "$LEANHARNESS_SCRATCH/lean_harness/slurm/" 2>/dev/null \
  || { echo "REFUSING: unresolved placeholders above. Fill them in from hyakalloc."; exit 1; }
```

---

## ENVIRONMENT VARIABLES (RE-EXPORT IN EVERY NEW SHELL / SALLOC / SBATCH)

These do **not** persist across a new login shell, a new `salloc` session, or an sbatch script. **Re-export them at the top of every Step (1–5) run block and inside the sbatch.** If `lean`/`lake` is "command not found", you forgot this.

```bash
export LEANHARNESS_SCRATCH=/gscratch/<GROUP>/$USER/leanharness
export ELAN_HOME="$LEANHARNESS_SCRATCH/elan"
export PATH="$ELAN_HOME/bin:$PATH"
export LEANHARNESS_PROJECT_DIR="$LEANHARNESS_SCRATCH/leanproj"
```

(These match `setup_lean.sh`'s internal values exactly — `setup_lean.sh` sets `ELAN_HOME=$LEANHARNESS_SCRATCH/elan` and `PROJ=$LEANHARNESS_SCRATCH/leanproj` itself, so keeping them identical is required.)

---

## IMMUTABLE VERSION PINS (DO NOT CHANGE — Lean is not backward-compatible)

- Lean toolchain: written to `lean-toolchain` as **`leanprover/lean4:4.15.0`** (NO `v` prefix — this is how elan names the 4.15.0 toolchain).
- Mathlib: git **tag `v4.15.0`** (`https://github.com/leanprover-community/mathlib4`) — the tag has the `v`.
- Lean REPL: commit **`21966799da3691a0912b5a15193585bd2dd7165d`** (`https://github.com/leanprover-community/repl`).

**Important reconciliation (do not "fix" this):** the elan/Lean *toolchain* string is `leanprover/lean4:4.15.0` **without** a `v`; only the *git tags* for Mathlib/REPL carry version-like strings. `lean --version` must contain the substring `4.15.0`. The file `$LEANHARNESS_PROJECT_DIR/lean-toolchain` must contain exactly the one line `leanprover/lean4:4.15.0`. If you see `leanprover/lean4:4.15.0` on disk, that is **correct** — do NOT change it to `v4.15.0`. Any drift breaks the Mathlib prebuilt-olean cache and forces a multi-hour recompile.

---

## HARD GUARDRAILS (READ BEFORE DOING ANYTHING)

1. **NEVER run heavy builds or compute on a Hyak login node.** Builds (`setup_lean.sh`, `lake build`, REPL compile) and all harness runs go on a compute node obtained via `salloc`/`sbatch`. The `module` command is also disabled on login nodes. On the login node you may run ONLY: `hyakalloc`, `hyakstorage`, lightweight git metadata ops, and the placeholder-grep guard. **Do NOT run `setup_lean.sh` on the login node.**
2. **NEVER change the version pins above.** They are immutable.
3. **NEVER install Lean/Mathlib/elan under `$HOME`.** `$HOME` is 10 GB / ~250k inodes and will blow up (Mathlib alone is tens of thousands of small olean files). Everything goes under `/gscratch/<GROUP>/$USER`.
4. **Validate each step's acceptance test before proceeding.** Do not chain steps optimistically.
5. **If a required value is unknown, STOP and ASK the user.** Specifically: `GROUP`, `PARTITION`, the ProofBridge source, and the generated-proofs JSONL for a real Step 5 run.
6. **If an acceptance test fails, STOP and ASK / diagnose — do not fabricate success, do not silently rewrite working v1 code, and do not "route around" a failure by loosening a pin or skipping verification.**
7. The v1 harness in `lean_harness/` is **already written and mostly correct**. Most of its design must be PRESERVED (warm-REPL env reuse, wall-clock timeout reader thread, `start_new_session` + `os.killpg` teardown, resumable append-per-record JSONL, spawn context, import-only strip regex, and the existing multi-line opportunistic `_read_response`). You are applying **surgical fixes**, not a rewrite.
8. **Pre-flight quota/inode gate (Step 0):** before cloning anything large or building, confirm free space and inodes; STOP if low (details in Step 0).
9. **Do not burn free-but-real ckpt compute on a deterministic failure.** `--requeue` is for preemption only. If more than one array task fails for a non-preemption reason, `scancel` the whole array and diagnose before resubmitting (details in Step 5).

---

## STEP 0 — Acquire the project on Hyak (with a quota/inode pre-flight)

**Goal:** get the ProofBridge datasets and the existing `lean_harness/` code onto Hyak scratch, without exhausting the lab storage slice.

### 0a. Determine group, partition, and check quota/inodes (login node OK)

```bash
hyakalloc      # read GROUP (Account) and PARTITION; if empty/ambiguous, STOP and ASK
hyakstorage    # show /gscratch/<GROUP> usage: bytes used/limit AND files(inodes) used/limit
```

**Pre-flight gate — STOP and ASK the user if EITHER is true:**
- free space on `/gscratch/<GROUP>` is **< ~30 GB**, or
- free inodes are low (Mathlib's cache adds tens of thousands of small files; a near-full inode quota will fail mid-build).

Lab `/gscratch` slices are commonly ~1 TB and inode-limited. The Mathlib olean cache (re-downloadable) is the bulky/inode-heavy part; harness results are small. If space is tight, you may park the **regenerable** Mathlib cache under `/gscratch/scrubbed/$USER/...` — but note `/gscratch/scrubbed` auto-deletes files after ~21 days, so **never** put results, code, or anything irreplaceable there. Default: keep everything under `/gscratch/<GROUP>/$USER/leanharness` unless the quota gate forces otherwise; if it does, STOP and ASK before relocating.

### 0b. Set scratch root and create it

```bash
export LEANHARNESS_SCRATCH=/gscratch/<GROUP>/$USER/leanharness
mkdir -p "$LEANHARNESS_SCRATCH"
```

### 0c. Obtain ProofBridge datasets — **rsync from the user's Mac is the PRIMARY path**

ProofBridge is Jana et al., *ProofBridge* (arXiv:2510.15681). The user already has it cloned locally at `~/Desktop/Gemma_Lean/ProofBridge`. There is **no reliable public clone URL to hardcode**, so do NOT `git clone` a guessed owner. Ask the user to rsync it from their Mac (this also avoids a large clone on the login node):

```bash
# (user runs this on their Mac, NOT on Hyak)
rsync -av ~/Desktop/Gemma_Lean/ProofBridge/ \
  <UWNETID>@klone.hyak.uw.edu:/gscratch/<GROUP>/<UWNETID>/leanharness/ProofBridge/
```

To save space/inodes you only strictly need two subtrees: `datasets_validation/minif2f/` and the single `datasets_training/NuminaMath-LEAN-PF/step3Parts/dataset_step3Part-000000.csv`. The user may rsync just those if the full tree is large. If the user prefers a git clone and provides an exact URL, use `git clone --depth 1` (shallow) and run it **inside the Step 1 salloc** (compute nodes have internet), not on the login node. **If you cannot obtain ProofBridge by either route, STOP and ASK.**

### 0d. Obtain the `lean_harness/` code — rsync from the user's Mac

```bash
# (user runs this on their Mac, NOT on Hyak)
rsync -av ~/Desktop/Gemma_Lean/lean_harness/ \
  <UWNETID>@klone.hyak.uw.edu:/gscratch/<GROUP>/<UWNETID>/leanharness/lean_harness/
```

**Acceptance test:**

```bash
ls "$LEANHARNESS_SCRATCH/lean_harness/setup_lean.sh" \
   "$LEANHARNESS_SCRATCH/lean_harness/smoke_test.py" \
   "$LEANHARNESS_SCRATCH/lean_harness/harness/repl_worker.py" \
   "$LEANHARNESS_SCRATCH/lean_harness/harness/checker.py" \
   "$LEANHARNESS_SCRATCH/lean_harness/harness/__init__.py"
ls "$LEANHARNESS_SCRATCH/ProofBridge/datasets_validation/minif2f/dataset.jsonl"
ls "$LEANHARNESS_SCRATCH/ProofBridge/datasets_training/NuminaMath-LEAN-PF/step3Parts/dataset_step3Part-000000.csv"
```

All paths must exist.

**On failure:** if `lean_harness/` is **absent**, STOP and ask the user to rsync it — do NOT regenerate v1 from scratch (you would lose the verified design). If ProofBridge dataset files are missing, STOP and ask for the rsync/clone.

---

## STEP 1 — Environment + Lean/Mathlib/REPL setup (on an interactive CPU node)

**Goal:** install elan + Lean 4.15.0 + Mathlib v4.15.0 (cached oleans) + the pinned REPL, all under scratch, via the existing `setup_lean.sh` — with a real cache-hit check so a silent multi-hour recompile cannot slip through.

Get an interactive CPU node (network works on compute nodes). **Prefer a non-preemptible lab partition for this one-time build**, because a ckpt preemption mid-build leaves a half-populated scratch. Use `ckpt-all` only if you have no lab partition; if so, be ready to re-run (see idempotency note).

```bash
salloc -A <GROUP> -p <PARTITION> -N 1 -c 4 --mem=16G --time=4:00:00
```

On the allocated node, re-export the env vars (they did NOT persist into this new session) and run setup:

```bash
export LEANHARNESS_SCRATCH=/gscratch/<GROUP>/$USER/leanharness
export ELAN_HOME="$LEANHARNESS_SCRATCH/elan"
export PATH="$ELAN_HOME/bin:$PATH"
export LEANHARNESS_PROJECT_DIR="$LEANHARNESS_SCRATCH/leanproj"
bash "$LEANHARNESS_SCRATCH/lean_harness/setup_lean.sh" 2>&1 | tee "$LEANHARNESS_SCRATCH/setup_lean.log"
```

`setup_lean.sh` installs elan pinned to `leanprover/lean4:4.15.0`, creates the lake project via `lake new`, removes any `lakefile.toml`, writes `lakefile.lean` (requiring Mathlib `@ "v4.15.0"` and REPL `@ "21966799..."`), writes `lean-toolchain` = `leanprover/lean4:4.15.0`, then runs `lake update && lake exe cache get && lake build`. `lake exe cache get` downloads prebuilt Mathlib oleans so Mathlib is **not** recompiled. The script's `default_target` is `lean_lib «Leanproj»`; `lake new` scaffolds a matching `Leanproj.lean` root, so `lake build` of that target succeeds — **but you must confirm `lake build` exits 0 anyway** (see acceptance). If `lake build` errors on a missing `Leanproj` library root, the simplest safe fix is to ensure an (even empty) `$LEANHARNESS_PROJECT_DIR/Leanproj.lean` exists; the harness itself only needs `lake exe repl` + runtime `import Mathlib`.

**Idempotency note (ckpt only):** if the build was preempted, just re-run `setup_lean.sh`. It is re-runnable: elan install is guarded by `command -v`, the project dir is guarded by `[ ! -d ]`, and `lake exe cache get` re-fetches cleanly after a partial download. Re-running after a partial cache get is safe and `lake build` will be incremental.

**Acceptance test (must pass ALL — these specifically catch a cache miss / silent recompile):**

```bash
# 1. toolchain string is EXACTLY the pinned (no-v) string
test "$(cat "$LEANHARNESS_PROJECT_DIR/lean-toolchain")" = "leanprover/lean4:4.15.0" \
  || { echo "X toolchain drift"; exit 1; }

# 2. lean version contains 4.15.0
lean --version | grep -q "4.15.0" || { echo "X lean version"; exit 1; }

# 3. setup did NOT recompile all of Mathlib (cache hit). A miss prints 'Building Mathlib.*';
#    a hit unpacks cached oleans. Fail loudly if Mathlib was built from source.
! grep -qE "Building Mathlib" "$LEANHARNESS_SCRATCH/setup_lean.log" \
  || { echo "X Mathlib was COMPILED, not cached -> pin/cache mismatch. STOP."; exit 1; }

# 4. Mathlib oleans are actually present on disk (cache landed)
MLIB_OLEAN="$LEANHARNESS_PROJECT_DIR/.lake/packages/mathlib/.lake/build/lib/Mathlib"
test -d "$MLIB_OLEAN" && [ "$(find "$MLIB_OLEAN" -name '*.olean' | head -1)" ] \
  || { echo "X no Mathlib oleans found -> cache get did not populate. STOP."; exit 1; }

# 5. REPL runs AND the import-Mathlib env path works quickly (bounds the warm-import time).
#    Cache hit: import Mathlib ~1-3 min. If this hangs for many minutes, you have a cache miss.
cd "$LEANHARNESS_PROJECT_DIR"
printf '{"cmd": "import Mathlib"}\n\n{"cmd": "#eval 1+1"}\n\n' | timeout 600 lake exe repl
```

Test 5 must emit JSON objects (an env id for the import, no error for `#eval`) and finish well under the 600 s timeout. A timeout there means a cache miss is recompiling Mathlib — STOP, do not let it run for hours.

**On failure:**
- Test 3/4 trip, or `lake exe cache get` says "found nothing", or `lake build` starts compiling Mathlib → **pin/cache mismatch**. Verify `lean-toolchain` is exactly `leanprover/lean4:4.15.0` (NOT `v4.15.0` — that would itself be the bug) and the lakefile Mathlib rev is exactly `v4.15.0`. Do NOT change the pins; fix whatever made them disagree. If it persists, `lake clean` then re-run; if still failing, STOP and report.
- Network errors during clone/cache → confirm you are on a compute node with internet, retry. Login-node-only `module` errors mean you are on the wrong node — STOP.
- Quota/inode errors → `ELAN_HOME` or the project is under `$HOME`, or scratch is full; re-export the scratch vars, re-check Step 0a's gate, and STOP if it recurs.

---

## STEP 2 — Apply V1 code-review fixes, then run the smoke test

**Goal:** fix the verified blocker/major bugs in the v1 harness, then prove the engine works end to end. The current code is at `lean_harness/harness/{checker.py,repl_worker.py}`; verify each cited symbol against the file before editing.

**Pin the REPL message schema empirically FIRST (prerequisite for Fixes 2.2/2.6).** Before changing sorry-detection, capture what the pinned REPL commit actually emits for a `sorry` proof, so your matcher is grounded in observed output, not assumption:

```bash
cd "$LEANHARNESS_PROJECT_DIR"
printf '{"cmd": "import Mathlib"}\n\n{"cmd": "theorem t : True := by sorry", "env": 0}\n\n' \
  | lake exe repl
```

Record the actual `sorries` array and the `messages[].data` warning text (note whether the quotes around `sorry` are ASCII `'...'` or Unicode `‘...’`). Match against what you observe. (If the env id from the first response is not `0`, use the one returned.)

Apply these **surgical edits** (preserve everything else):

**Fix 2.1 (BLOCKER — import stripping).** In `harness/checker.py`, `build_snippet`/`check_one` currently strip `import` lines only from a `header` field that the real miniF2F data does NOT have (all 244 rows embed `import Mathlib` / `import Aesop` inside `formal_statement`). Change `build_snippet` to run `strip_imports` over the **full assembled snippet** (concatenation of header + formal_statement + formal_proof), not just `header`. Keep the import regex anchored to `^\s*import\s+` only — `set_option` and `open` lines MUST survive (miniF2F bakes `set_option maxHeartbeats 0` and `open BigOperators Real Nat Topology Rat` into `formal_statement`; both are required).

**Fix 2.2 (MAJOR — sorry detection; version-tolerant).** In `harness/repl_worker.py` `_interpret`, the current signal is `has_sorry = bool(sorries) or any("sorry" in (m.get("data","") or "") for m in msgs)` — the bare-substring half false-positives on the literal token `sorry` in comments/identifiers. Replace it with:
- **Primary, authoritative signal:** `bool(sorries)` (structured, version-stable).
- **Message fallback:** match the warning **phrase**, tolerant to surrounding text and ASCII/Unicode quotes, using the text you observed in the schema-pinning step. Use a regex, NOT `==` (an exact-equality match is version-fragile and silently fails to flag a real `:= by sorry`):
  ```python
  import re
  _SORRY_RE = re.compile(r"declaration uses ['‘]?sorry['’]?")
  has_sorry = bool(sorries) or any(_SORRY_RE.search(m.get("data", "") or "") for m in msgs)
  ```
  Matching the phrase (not the bare token) is what avoids the comment false-positive. Keep `ok = (not errors) and (not has_sorry)`.

**Fix 2.3 (DO NOT REWRITE — verify only).** The plan originally proposed forcing blank-line response framing. **Do not do this.** The existing `_read_response` already accumulates multi-line stdout and does an opportunistic `json.loads` that only succeeds on a complete object (no valid JSON prefix exists for a `{...}` object), so it is already desync-safe; the REPL's blank line is an *input* convention and responses are not guaranteed to be blank-line terminated. Forcing mandatory blank-line framing would block until timeout on every call if the pinned REPL omits a trailing blank line, and would violate Guardrail 7. **Action: leave `_read_response` as-is.** Only if you observe a concrete desync against the pinned commit (capture raw stdout to prove it) may you add blank-line detection as a *secondary* cue, never as the primary framer.

**Fix 2.4 (BLOCKER — silent item loss on worker death, WITH working re-dispatch).** In `harness/checker.py` `check_batch`, the consume loop currently breaks on early worker death with only a `WARN: workers exited early` print (around lines 116–120) and returns truncated `results` — a crashed run then looks complete and can pass a `tc_pct` gate. Fix it so a truncated run can NEVER masquerade as complete:
1. Track outstanding item ids explicitly (`todo_ids`).
2. After the consume loop, compute `lost = todo_ids - {r['id'] for r in results}` (also subtract `already_done` ids from resume).
3. **Working re-dispatch** (the spawn-queue is one-shot with N `None` sentinels; a dead worker will not re-read a consumed item, so you must re-dispatch at the batch level): if `lost` and retries remain, **recursively call `check_batch` on just the lost items** with a **fresh pool** and `resume=True` (so the append-JSONL skip preserves already-written records). Use a **bounded** retry count (max 2 re-dispatches per id, threaded via a private kwarg like `_retries_left`). An item that still fails after the bound must be **written to the JSONL as a `repl_crash` dead-letter record** (so resume never re-attempts it and an array requeue cannot loop forever on a poison input).
4. **Completeness assertion** AFTER re-dispatch/dead-lettering: `assert len(results) + len(already_done) == len(items)` (or raise / return a `complete=False` flag). A genuinely incomplete run must FAIL loudly, not return quietly.

**Fix 2.5 (MAJOR — startup timeout; MINOR — exception breadth & heartbeat).** Two parts:
- In `checker.py`, the first `out_q.get` (line ~116) uses `timeout*2+120`, which is the per-proof timeout and does NOT account for the one-time Mathlib import; on a slow node the first result (which includes the import) can exceed it and falsely trip the "workers exited early" path. Make the **first** get window import-aware: `max(import_timeout, timeout*2) + 120` (read the worker's `import_timeout`, default 1800s). Additionally, before declaring workers dead, confirm they are actually dead (`p.exitcode is not None` / `not p.is_alive()` for all) rather than racing `is_alive()` during a long import.
- In `repl_worker.py` `check()`, broaden the except clause to also catch `AttributeError` and `ValueError` (e.g. write-to-closed-file) and return a `repl_crash` status.
- Emit a one-line `worker N: Mathlib imported` heartbeat after the per-worker import so a slow import is distinguishable from a hang.

**Add 2.6 (regression cases in `smoke_test.py`).** Extend the smoke test with: (a) a **real-data-shaped** row — empty `header`, imports inside `formal_statement`, a trivial true proof — asserting it type-checks (locks down Fix 2.1); (b) a clean proof whose comment contains the literal word `sorry`, asserting it is NOT flagged `has_sorry` (locks down Fix 2.2); (c) a genuine `:= by sorry` proof, asserting it IS flagged `has_sorry` (locks down the *other* direction of Fix 2.2 — exact-string matching would have silently missed this); (d) assert the snippet sent to the REPL still contains `set_option maxHeartbeats 0`.

Run it (on the compute node; re-export env vars first if this is a new session):

```bash
export LEANHARNESS_SCRATCH=/gscratch/<GROUP>/$USER/leanharness
export ELAN_HOME="$LEANHARNESS_SCRATCH/elan"; export PATH="$ELAN_HOME/bin:$PATH"
export LEANHARNESS_PROJECT_DIR="$LEANHARNESS_SCRATCH/leanproj"
cd "$LEANHARNESS_SCRATCH/lean_harness"
python smoke_test.py
```

**Acceptance test:** the script prints **`SMOKE TEST PASSED`** and exits 0 (all original cases plus the new 2.6 regression cases pass). (Stage A = no-Mathlib true/false snippets; Stage B = Mathlib import + sorry rejection — defined inside `smoke_test.py`; the printed-banner + exit-0 check is sufficient.)

**On failure:**
- A real-data-shaped row reported `type_error` → Fix 2.1 incomplete (imports still reaching the env). Re-check that `strip_imports` runs over the whole snippet.
- The `sorry`-in-comment case flagged `has_sorry`, OR the genuine `:= by sorry` case was NOT flagged → Fix 2.2 matcher wrong. Re-check it matches the observed warning phrase (regex, tolerant quotes) and that `bool(sorries)` is primary.
- Hang at Stage B → confirm the heartbeat prints; if the Mathlib import exceeds the startup window, raise the import-aware first-get timeout (2.5), not the per-proof timeout. If the REPL response schema (`env`/`sorries`/warning text) does not match what you pinned for commit `21966799`, STOP and report the actual JSON.

---

## STEP 3 — Gold-proof shakedown driver

**Goal:** prove the instrument agrees with ground truth by re-type-checking proofs the dataset already certified as compiling. If known-good gold proofs don't pass, the instrument (or the environment) is wrong. **Fix 2.4 (completeness) is a hard prerequisite of this step** — a truncated run must not be able to pass the gate.

Create `lean_harness/shakedown.py`. Reuse `harness.check_batch` and `harness.summarize` unchanged.

- **CSV path:** `$LEANHARNESS_SCRATCH/ProofBridge/datasets_training/NuminaMath-LEAN-PF/step3Parts/dataset_step3Part-000000.csv`
- **Columns (exact):** `uuid, question_type, has_fl_proof?, fl_proof_compiles?, has_nl_proof?, has_soln_description?, soln_description, informal_statement, informal_proof, formal_statement, formal_proof, fl_proof_compilation_REPLerror`
- **Filter:** keep a row iff `row['has_fl_proof?']=='yes' AND row['fl_proof_compiles?']=='yes'`. Do NOT filter on `has_nl_proof?` (training-only flag). Take rows in **file order** and keep the **first n** that pass the filter. **Assert `len(items)==n`** and STOP (sys.exit 1) if fewer than `n` qualifying rows exist — the gate denominator must be unambiguous.
- **Critical structure:** the `formal_proof` column is a **complete self-contained Lean file** (`import Mathlib` + full theorem signature + body), and may begin with a multi-line `/- ... -/` block comment. `formal_statement` is signature-only. Feed **`formal_proof` ALONE** — do NOT concatenate statement + proof (duplicate signature → parse/duplicate error). Because `_read_response` parses by JSON completeness (not blank lines — see Fix 2.3), a blank line inside the proof or its block comment does NOT truncate it; keep it that way.
- **Item shape:** `{"id": row['uuid'], "header": "", "formal_statement": "", "formal_proof": row['formal_proof']}` — so `build_snippet` returns just `formal_proof` with its `import Mathlib` line stripped.
- **Large fields:** call `csv.field_size_limit(10**7)` before reading (proofs are large).
- **Summarize over the JSONL, not the return value:** on a resumed run, `check_batch` returns only *newly processed* records (possibly `[]`). So `run_shakedown` must **re-read all rows from `out_jsonl`** and run `summarize()` over those, AND verify completeness (`#records_in_jsonl == len(items)`) before reporting `tc_pct`.

Required signatures:

```python
def load_gold_rows(csv_path: str, n: int, *, require_compiles: bool = True) -> list[dict]: ...
def run_shakedown(csv_path: str, n: int = 50, *, out_jsonl: str,
                  n_workers: int | None = None, timeout: float = 300.0) -> dict: ...
    # items = load_gold_rows(...); assert len(items)==n
    # check_batch(items, out_jsonl=out_jsonl, resume=True)   # writes/append per record
    # records = [json.loads(l) for l in open(out_jsonl)]     # re-read ALL rows
    # assert len(records) == len(items)                       # completeness gate (ties to Fix 2.4)
    # return summarize(records)
```

Print `summarize()` and `sys.exit(1)` if below the pass threshold OR if the completeness assertion fails (mirror `smoke_test.py`). Treat "incomplete run" as a DISTINCT failure from "low tc_pct" so a crash cannot masquerade as a pass.

Run:

```bash
cd "$LEANHARNESS_SCRATCH/lean_harness"
python shakedown.py --csv "$LEANHARNESS_SCRATCH/ProofBridge/datasets_training/NuminaMath-LEAN-PF/step3Parts/dataset_step3Part-000000.csv" \
                    --n 50 --out "$LEANHARNESS_SCRATCH/shakedown_results.jsonl"
```

**Acceptance test:** completeness holds (`#records == 50`) AND `summarize(records)['tc_pct'] >= 98.0` (expectation ~100%; a small tail is allowed only for resource-pressure timeouts).

**What a low number IMPLIES (diagnose by status, do not hand-wave):**
- `status=='type_error'` on rows marked `fl_proof_compiles?=='yes'` → **ENVIRONMENT/PIN MISMATCH**. NuminaMath proofs only `import Mathlib` with no `open`, so this points at the version pin / unfetched cache. **STOP and re-verify Step 1** (especially acceptance tests 3/4).
- `status in {timeout, repl_crash}` → **HARNESS/RESOURCE** issue (timeout too low, OOM, worker crash). Raise `timeout`/`--mem`, reduce workers.
- `status=='parse_error'` → harness framing bug (CSV newline/escaping mangled the proof). Check `field_size_limit` and that no truncation occurs at a blank line inside the proof's leading block comment.

Clustered `type_error` ⇒ environment; scattered `timeout`/`crash` ⇒ resource. Do not conflate them, and do not proceed to Step 4 until the shakedown passes.

---

## STEP 4 — SC bidirectional-equivalence checker

**Goal:** build the semantic-correctness primitive: given a generated statement `T_gen` and a gold statement `T_gold`, kernel-check that they are equivalent by proving `__sc_lhs <-> __sc_rhs`. SC is the TC harness applied to an `<->` file; the Lean kernel decides (conservative — no false positives).

Create `lean_harness/harness/sc_checker.py`. Reuse `LeanReplWorker.check()` UNCHANGED.

### Snippet assembly (`build_sc_snippet`) — the binder→Prop rewrite is MANDATORY

A miniF2F/NuminaMath statement looks like `theorem NAME {a b c : R} (h : a*b*c = 1) (haux : ...) : <goal> := by`. You must turn the part between `theorem NAME` and `:= by` (i.e. `<binders> : <goal>`) into a **closed `Prop`**. Emitting `def __sc_lhs := <binders> : <goal>` is a **syntax error** — binders cannot follow `:=`. Binders are present in essentially every statement, so the rewrite is **always required, not "when needed"**:

1. Convert `<binders> : <goal>` into a quantified Prop, preserving bracket kinds:
   - implicit `{x : T}` → `∀ {x : T},`
   - instance `[I]` / `[name : I]` → `∀ [I],`
   - explicit `(x : T)` → `∀ (x : T),`
   - hypothesis binders `(h : P)` become antecedents `P →` (or keep as `∀ (h : P),` — either is fine as long as it is a valid closed Prop). Do **not** flatten implicit/instance binders into explicit ones.
   Wrap as `def __sc_lhs : Prop := <quantified Tgen>` and `def __sc_rhs : Prop := <quantified Tgold>`.
   The **distinct fixed names** `__sc_lhs` / `__sc_rhs` are the clash-avoidance device — **never emit two raw `theorem NAME`** (gold and generated usually share name/binders → duplicate-declaration error).
2. **Hoist** the union of both statements' `set_option` and `open` lines to the **top** (deduped), so notation (`BigOperators`, `Real`, etc.) resolves. **Strip `import` lines** (Mathlib is in the env).
3. Final file:
   ```
   <hoisted set_option/open lines>
   def __sc_lhs : Prop := <quantified Tgen>
   def __sc_rhs : Prop := <quantified Tgold>
   example : __sc_lhs ↔ __sc_rhs := by
     <proof>
   ```

**You MUST unit-test the binder→Prop rewrite on a binder-heavy statement BEFORE the rfl self-test** (the rfl test is meaningless if the snippet doesn't parse). Include a mixed-binder fixture, e.g. `theorem ex {a b : ℝ} [Nonempty α] (h : a = b) : a + 0 = b := by rfl`, and assert the produced `def __sc_lhs : Prop := ...` parses and type-checks via `worker.check`.

### Tactic ladder (deterministic default judge, exact paper set, in order)

- Whole-goal: `rfl` ; `simp` (**NO args** — needing explicit lemmas is, by design, a semantic mismatch, not a pass) ; `ring`.
- Aux-variable: `constructor <;> intro h <;> simpa using h` ; and the paper template
  ```
  constructor
    . intro; simp; ring
    . simp; intros; nlinarith
  ```
- Cheap bridges: `intro h; exact h`.

Each candidate is a full proof string; the first kernel-accepted one wins.

Required signatures:

```python
ALLOWED = ["rfl", "simp", "ring", "constructor", "intro", "intros", "nlinarith"]

def build_sc_snippet(t_gen: str, t_gold: str, proof: str) -> str: ...
JudgeFn = Callable[[str, str, list[str]], list[str]]      # -> ordered candidate proof strings (<=5)
def tactic_ladder(t_gen: str, t_gold: str, allowed: list[str]) -> list[str]: ...   # the default JudgeFn
def check_sc(worker, t_gen, t_gold, *, judge=tactic_ladder, max_tries=5, tc_passed=None) -> dict:
    # GATE: if tc_passed is False -> {"sc": False, "status": "tc_gate_skipped"} WITHOUT calling Lean
    # else: for i, p in enumerate(judge(t_gen,t_gold,ALLOWED)[:max_tries]):
    #           r = worker.check(build_sc_snippet(t_gen,t_gold,p))
    #           if r.ok: return {"sc": True, "tries": i+1, "proof": p, "status": "sc_pass"}
    #       return {"sc": False, "tries": <n_candidates>, "status": "sc_fail"}
```

**Conservatism rules:** only `worker.check(...).ok` (no errors AND no sorry) counts as SC pass. SC is **gated on TC** — only call `check_sc` for items whose TC `ok==True` (pass `tc_passed=row['ok']`). Keep `tactic_ladder` the default so the harness is **CPU-only and needs no API key**. Optionally add a `gemini_judge(t_gen, t_gold, allowed)` JudgeFn (Gemini 2.5 Pro, up to 5 candidate proofs restricted to `ALLOWED`) as an opt-in plug — but it must NOT be the default.

### Self-test (with CONCRETE pinned inputs so the gate is reproducible)

Write a `sc_smoke` function / `__main__` that constructs a `LeanReplWorker` and asserts:
- **binder rewrite parses:** the mixed-binder fixture above produces a parseable `def __sc_lhs : Prop := ...`.
- **identical pair passes via `rfl`:** `T_gen = T_gold = "theorem a : 1 + 1 = 2 := by rfl"` → `check_sc` returns `sc=True`, `status=="sc_pass"`, proof `rfl`.
- **obviously-different pair fails:** `T_gen = "theorem a (n : Nat) : n = n := by rfl"` vs `T_gold = "theorem b : (1:Nat) = 2 := by rfl"` → `sc=False`, `status=="sc_fail"`. (These are pinned so no tactic accidentally bridges them.)
- **TC-gate skip:** `check_sc(worker, t, t, tc_passed=False)` returns `status=="tc_gate_skipped"` without touching Lean.

**Acceptance test:**

```bash
cd "$LEANHARNESS_SCRATCH/lean_harness"
python -m harness.sc_checker      # or: python sc_smoke.py
```

Binder-rewrite fixture parses; identical `T↔T` → `sc=True` (`sc_pass`, via `rfl`); the pinned different pair → `sc=False` (`sc_fail`); the `tc_passed=False` case → `tc_gate_skipped` without touching Lean.

**On failure:**
- Identical pair fails `rfl`, or the binder fixture won't parse → `build_sc_snippet` malformed (check the mandatory binder→∀/→ rewrite, bracket preservation, hoisting, and that two raw theorems are NOT emitted).
- Different pair "passes" → a tactic is too aggressive or `.ok` is mis-read; confirm `simp` has no args and `ok` requires no errors and no sorry.
- Notation errors (`unknown identifier`) → `open` lines were not hoisted.

---

## STEP 5 — SLURM array job for the 244 miniF2F problems

**Goal:** shard the 244 miniF2F eval problems across array tasks (CPU-only, resumable across ckpt preemption), run TC then TC-gated SC vs gold `formal_statement`, and merge.

- **Input dataset:** `$LEANHARNESS_SCRATCH/ProofBridge/datasets_validation/minif2f/dataset.jsonl` (exactly 244 rows; `id == name`; `formal_proof == "sorry"` for all rows — this set is for **generated** proofs + SC vs gold `formal_statement`, NOT for TC of golds). miniF2F has **no `header` field** — imports/`set_option`/`open` are inside `formal_statement`.
- **Generated-proofs JSONL (`generated.jsonl`)** keyed by `id` supplies the model's `T_gen`/proof. **Schema:** one JSON object per line, `{"id": <same id as dataset>, "formal_statement": <T_gen>, "formal_proof": <generated proof string>}`. **Provenance:** produced downstream by DiffusionGemma/Gemma; for THIS build it does not exist yet.
  - **Dry-run behavior when `generated.jsonl` is absent/placeholder:** `run_shard.py` must **tolerate a missing gen file** — fall back to **TC-only against the gold `formal_statement` with a placeholder proof** (so the scaffold runs end-to-end) and log a clear one-line warning `WARN: no generated.jsonl; running TC-only scaffold (no real SC)`. **Before any REAL measurement run, STOP and ASK the user for `generated.jsonl`.**

Create `lean_harness/slurm/run_shard.py`. **The body below is PSEUDOCODE — align it to the REAL `check_batch` signature:** `check_batch(items, project_dir=None, n_workers=None, timeout=300.0, out_jsonl=None, resume=True)`, which reads workers from `$LEANHARNESS_WORKERS` when `n_workers is None`. Do **not** pass a shell variable like `$SLURM_CPUS_PER_TASK` into Python; either rely on the exported `LEANHARNESS_WORKERS` env, or read `int(os.environ["SLURM_CPUS_PER_TASK"])` inside Python.

```python
def main(dataset, gen, shard, nshards, out):
    # load dataset.jsonl (244 rows) + generated.jsonl keyed by id (tolerate missing -> TC-only scaffold)
    # STABLE sharding (invariant to re-export/requeue): sort rows by id, then keep
    #   rows where sorted_index % nshards == shard      # NOT raw line_index
    # TC: check_batch(shard_items, out_jsonl=f"{out}/sc_shard_{shard:03d}.jsonl", resume=True)
    #     (workers come from LEANHARNESS_WORKERS env; do not pass $SLURM_CPUS_PER_TASK literally)
    # SC: for TC-passers (row['ok']==True), check_sc(worker, t_gen, t_gold=gold formal_statement,
    #                                                 tc_passed=row['ok']); append to the SAME per-shard JSONL
    # --merge mode: concat sc_shard_*.jsonl -> sc_all.jsonl, dedup by id (last wins),
    #   then ASSERT set-equality of merged ids == the 244 dataset ids (not just count);
    #   WARN on any id appearing in >1 shard file; LOG count of dataset ids with no generated entry;
    #   print summarize() (computed over the merged records read back) + SC numerator (TC AND SC).
```

Notes on correctness: shard on a **stable key (sorted id), not raw line index**, so every task and every requeue agree on the partition. In `--merge`, assert **set-equality** of merged ids vs the 244 dataset ids (a count-only check can hide a per-shard join gap). Compute `summarize()` over records **read back** from the merged JSONL, never over a `check_batch` return value (resume returns only new records).

Create `lean_harness/slurm/sc_array.sbatch` (fill `<GROUP>`/`<PARTITION>` from `hyakalloc`; the placeholder-grep guard must pass before submitting). **Submit from `$LEANHARNESS_SCRATCH/lean_harness/` after `mkdir -p logs`**, because `#SBATCH -o/-e` resolve relative to the submission cwd at submit time (before the script's own `mkdir`):

```bash
#!/bin/bash
#SBATCH --job-name=sc_minif2f
#SBATCH -A <GROUP>                   # account == group from hyakalloc
#SBATCH -p <PARTITION>               # e.g. a lab partition, or ckpt-all (free, preemptible)
#SBATCH --array=0-15%8               # NSHARDS=16 (~15 problems each); %8 caps concurrency
#SBATCH -N 1
#SBATCH -c 8
#SBATCH --mem=32G
#SBATCH --time=3:30:00               # comfortably INSIDE ckpt's ~4-5h requeue window
#SBATCH --requeue                    # for PREEMPTION only (see deterministic-failure rule below)
#SBATCH -o logs/sc_%A_%a.out         # submit from lean_harness/ with logs/ already created
#SBATCH -e logs/sc_%A_%a.err
set -euo pipefail
NSHARDS=16                           # single source of truth; must match --array upper bound+1
export LEANHARNESS_SCRATCH=/gscratch/<GROUP>/$USER/leanharness
export ELAN_HOME="$LEANHARNESS_SCRATCH/elan"; export PATH="$ELAN_HOME/bin:$PATH"
export LEANHARNESS_PROJECT_DIR="$LEANHARNESS_SCRATCH/leanproj"
export LEANHARNESS_WORKERS=$SLURM_CPUS_PER_TASK
OUTDIR="$LEANHARNESS_SCRATCH/sc_out"; mkdir -p "$OUTDIR" logs
cd "$LEANHARNESS_SCRATCH/lean_harness"
python slurm/run_shard.py \
  --dataset "$LEANHARNESS_SCRATCH/ProofBridge/datasets_validation/minif2f/dataset.jsonl" \
  --gen     "$LEANHARNESS_SCRATCH/generated.jsonl" \
  --shard   "$SLURM_ARRAY_TASK_ID" --nshards "$NSHARDS" --out "$OUTDIR"
```

Resource/timeout arithmetic (must hold with margin for one requeue): per-problem `timeout`=300s and `import_timeout`=1800s must both be well under `--time`=3:30:00. Worst case per shard ≈ `import_timeout + (problems_per_shard × timeout)` ≈ `1800 + 15×300` = `6300s ≈ 1.75h`, comfortably inside 3.5h. CPU-only (NO `--gres=gpu`). Keep array width modest (8–16) so each task amortizes one Mathlib import over ~15 problems; do NOT request 244 single-problem tasks. The per-problem timeout being << wall clock guarantees one stuck proof cannot burn the allocation; the dead-letter from Fix 2.4 guarantees a poison input cannot loop forever under `--requeue`.

**Requeue discipline (avoid burning free ckpt compute on a real bug):** `--requeue` is for SLURM preemption only. If **more than one** array task exits for a **non-preemption** reason (e.g. bad gen file, wrong column, code error), **`scancel` the whole array and diagnose before resubmitting** — do not let a deterministic failure auto-requeue indefinitely. Gate the full 16-task submit on the 2-task dry run passing first.

**Acceptance test (2-task dry run that ACTUALLY covers all 244):** a 2-of-16 run would only touch ~30 ids and cannot cover 244 — so for the dry run set `NSHARDS=2` AND `--array=0-1` together (single source of truth), so the two shards partition all 244:

```bash
cd "$LEANHARNESS_SCRATCH/lean_harness"
mkdir -p logs
# placeholder guard must pass first:
! grep -RnE '<GROUP>|<ACCOUNT>|<PARTITION>|<UWNETID>' slurm/ || { echo "fill placeholders"; exit 1; }
# dry run: a copy of the sbatch with NSHARDS=2 and #SBATCH --array=0-1
sbatch slurm/sc_array_dryrun.sbatch        # the 2-shard copy (NSHARDS=2, --array=0-1)
squeue --me
# after both tasks finish:
python slurm/run_shard.py --merge --out "$LEANHARNESS_SCRATCH/sc_out"
```

Both tasks complete; `sc_shard_000.jsonl` and `sc_shard_001.jsonl` exist and **together cover all 244 ids** (merge asserts set-equality, not just count); `--merge` produces `sc_all.jsonl` and prints `summarize()` + the SC numerator. Re-submitting the same array after a kill must skip already-done ids (resume works).

**On failure:**
- Job rejected → wrong `<GROUP>`/`<PARTITION>` or no access. Run `hyakalloc`, fix, and if still rejected, STOP and ASK.
- Task hangs at start with no progress → Mathlib import slow; check the worker heartbeat (Fix 2.5) and the import-aware first-get timeout.
- Merge set-equality assert fires → the sorted-id `% nshards` sharding or id keying is wrong, or a shard is missing. Do not "dedup last-wins" your way past a true coverage gap.
- Preemption loses results → confirm `resume=True`, per-shard append-only JSONL, and `#SBATCH --requeue`.
- A task keeps re-failing on requeue → it is a deterministic bug, not preemption. `scancel` the array, diagnose, fix, resubmit.

---

## DELIVERABLES CHECKLIST

- [ ] **Vars:** `GROUP`/`PARTITION`/`UWNETID` filled in from `hyakalloc`; `ACCOUNT==GROUP`, `$USER==UWNETID` understood; placeholder-grep guard passes.
- [ ] **Step 0:** quota/inode pre-flight passed; ProofBridge + `lean_harness/` on `/gscratch/<GROUP>/$USER/leanharness` (ls passes).
- [ ] **Step 1:** elan/Lean/Mathlib/REPL under scratch; `lean-toolchain`==`leanprover/lean4:4.15.0`; `lean --version` has `4.15.0`; NO "Building Mathlib"; oleans present; `import Mathlib` REPL call returns under 600s.
- [ ] **Step 2:** Fixes 2.1, 2.2 (tolerant regex), 2.4 (re-dispatch + dead-letter + completeness), 2.5 (import-aware timeout + broadened except + heartbeat) applied; Fix 2.3 LEFT AS-IS (verify-only); 2.6 regression cases (incl. genuine `:= by sorry`) added; `smoke_test.py` prints **SMOKE TEST PASSED**.
- [ ] **Step 3:** `shakedown.py` written; `len(items)==50`; completeness holds; `tc_pct >= 98%`; summarized over JSONL not return value.
- [ ] **Step 4:** `harness/sc_checker.py` written; binder→Prop rewrite unit-tested and parses; `T↔T` passes via `rfl`; pinned different pair fails; TC-gate skip works.
- [ ] **Step 5:** `slurm/run_shard.py` (stable sorted-id sharding, real `check_batch` signature, gen-file fallback) + `slurm/sc_array.sbatch` (--time 3:30, NSHARDS single source of truth, absolute-cwd log handling) written; 2-task (NSHARDS=2) dry run covers all 244 with set-equality assert; resume verified.
- [ ] Version pins unchanged; nothing heavy ran on the login node; requeue discipline understood.

## REPORT BACK TO THE USER (template)

```
Lean harness build on Hyak — status

Vars:         GROUP=<...>, PARTITION=<...>, UWNETID=<...> (ACCOUNT==GROUP).
Pre-flight:   /gscratch free space=<N>GB, free inodes=<M> (gate passed).
Environment:  Lean 4.15.0 / Mathlib v4.15.0 / REPL 21966799 at <scratch path>.
              Cache-hit verified (no "Building Mathlib"; oleans present; import under 600s).
Step 2 fixes: import-strip(2.1), tolerant sorry-detect(2.2), re-dispatch+dead-letter+completeness(2.4),
              import-aware startup timeout + broadened except + heartbeat(2.5), regressions(2.6).
              Fix 2.3 left as-is (existing _read_response verified desync-safe).
              Smoke test: PASSED / FAILED (<detail>).
Step 3 shakedown: len=50, complete, tc_pct=<N>% on gold proofs from step3Part-000000.csv.
              <if <98%: status breakdown + env-vs-resource diagnosis>.
Step 4 SC:    binder-rewrite parses; T<->T via rfl PASS; pinned different-pair FAIL; TC-gate skip OK.
Step 5 SLURM: 2-task (NSHARDS=2) dry run completed; merged sc_all.jsonl covers 244/244 (set-equality);
              resume verified; requeue discipline in place.
Blockers / asks: <e.g. need generated.jsonl for a real measurement run; any failed acceptance test>.
```

If any acceptance test failed or any required value (`GROUP`, `PARTITION`, `UWNETID`, ProofBridge source, `generated.jsonl`) was unknown, STOP at that step and ask the user rather than guessing.
