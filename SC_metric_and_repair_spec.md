# ProofBridge — SC metric + repair loop spec (extracted from the paper)

Source: Jana et al., *ProofBridge*, ICLR 2026 (arXiv:2510.15681). Extracted from the
full PDF — §4.3 (repair), §5.2 (metrics), Appendix A.2 (hyperparameters), Appendix A.3
(semantic equivalence). This is the spec for the parts **not in the released repo**:
the SC/faithfulness checker and the iterative repair loop.

Notation: `M_NL = ⟨T_NL, P_NL⟩` (NL theorem+proof), generated `M̃_FL = ⟨T̃_FL, P̃_FL⟩`,
gold `M_FL = ⟨T_FL, P_FL⟩`.

---

## 1. Type Correctness (TC) — already released

`M̃_FL` is type-correct iff `P̃_FL` proves `T̃_FL` and Lean's type-checker accepts it
**without any `sorry`**. This is what `checkLEAN.check_repl` / `check_compiles` already do.
Reported as pass@k for k ∈ {1,2,4,8,16,32}.

## 2. Semantic Correctness (SC) — MUST BE BUILT

SC is the faithfulness metric the whole project rides on. Key facts:

- **Computed only for TC-passing generations.** (TC is the gate; SC is measured on what survives.)
- **Reference-based.** It does NOT compare `T̃_FL` to the English `T_NL` directly. It compares
  the generated statement `T̃_FL` to the **gold Lean statement `T_FL`** (treated as a faithful
  translation of `T_NL`; the gold statements in miniF2F-Test-PF are mostly Numina expert-written).
  → Gold `T_FL` is in the released `datasets_validation/minif2f/dataset.jsonl` (`formal_statement`),
    so SC IS computable on the eval set.
- **Reduction to a Lean proof.** Equivalence is established by proving the biconditional
  `T̃_FL ↔ T_FL` in Lean. Both are `Prop`. Via Mathlib's `propext_iff : (a = b) ↔ (a ↔ b)`,
  proving the `↔` amounts to proving propositional equality of the two statements.
- **Equality notion = definitional + bounded propositional.** Syntactic equality is too strict
  (fails trivial notation diffs); full propositional equality is too permissive (proofs can be
  arbitrarily complex). Compromise: mainly check reduction to the same normal form, but allow
  some propositional equality *as long as it's provable within a bounded tactic budget*.
- **Who writes the proof:** an LLM judge (paper uses **Gemini 2.5 Pro**) is prompted **up to 5
  times** to synthesize the `↔` proof, restricted to a bounded tactic set.
- **Who decides:** the **Lean kernel**. The LLM only proposes a proof; the proof is fully
  type-checked. So SC is conservative — no false positives, but false negatives possible
  (genuinely-equivalent pairs whose proof needs tactics outside the bounded set are scored as
  mismatches).

### 2.1 Restricted tactic set (the heart of the metric)

Primary (cover most cases), tried roughly in this order:
- `rfl` — definitional equality. Tried first; suffices for the majority.
- `simp` **with NO arguments** — default simp set only. Deliberate: needing explicit lemma args
  implies a non-trivial rewrite = semantic distance ⇒ classified as a **mismatch**.
- `ring` — polynomial/algebraic identities (e.g. `x^2` vs `x*x`), which `rfl`/bare `simp` miss.

Additional (only for the "differ by an auxiliary variable" case, proven direction-by-direction):
- `constructor`, `intro` / `intros`, `simp`, `ring`, `nlinarith`.

Worked example from the paper (gold `Prop1` has aux var `v`; model output `Prop2` inlines it):
```lean
def Prop1 := (∀ (b h v : ℝ), (0 < b ∧ 0 < h ∧ 0 < v) → (v = 1/3*(b*h)) → (b = 30) → (h = 13/2) → v = 65)
def Prop2 := (∀ {B h : ℝ}, (B = 30) → (h = 6.5) → (1/3)*B*h = 65)
example : Prop1 ↔ Prop2 := by
  constructor
  · intro; simp; ring
  · simp; intros; nlinarith
```
This pair is equivalent under SC but would FAIL under the stricter BEq metric — the leniency
toward auxiliary-variable differences is a deliberate SC design choice.

### 2.2 SC algorithm (per type-correct candidate)
```
input: generated T̃_FL, gold T_FL  (+ their headers/imports)
build Lean file: the two statements + `theorem sc_equiv : T̃_FL ↔ T_FL := by <proof>`
for attempt in 1..5:
    proof ← LLM_synthesize_biconditional(T̃_FL, T_FL, allowed_tactics)
    ok    ← LeanKernelTypeCheck(file_with_proof)     # SAME harness as TC
    if ok: return SC_PASS
return SC_FAIL
```

### 2.3 Related metric to consider as a deterministic alternative
- **BEq / BEq+** (Poiroux et al., 2025): also reference-based bidirectional Lean equivalence,
  but **deterministic and CPU-efficient** (no LLM). More reproducible than SC, slightly less
  expressive (e.g. fails the aux-variable case above). Candidate for a reproducible baseline /
  cross-check alongside the LLM-based SC.

---

## 3. Iterative Proof Repair (Algorithm 1, §4.3) — MUST BE BUILT

Inference-time loop, **R_max = 5**. NOTE the subtlety: at inference there is no gold `T_FL`
for a fresh test problem, so the repair-time semantic check is `SemanticEquivalence(T_NL, T̃_FL)`
— an **LLM judge against the NL theorem** — which is softer than the eval-time SC metric
(which is vs gold `T_FL`, kernel-checked). Don't conflate the two.

```
input:  M_NL = ⟨T_NL, P_NL⟩, initial M̃_FL^(0)
output: verified M̃_FL or FAILURE
for i in 0 .. R_max-1:                       # R_max = 5
    syntaxOK    ← LeanTypeCheck(M̃_FL^(i))                 # reuse harness
    semanticsOK ← SemanticEquivalence(T_NL, T̃_FL^(i))     # LLM equivalence judge vs NL
    if syntaxOK and semanticsOK: return M̃_FL^(i)
    feedback ← GenerateFeedback(syntaxOK, semanticsOK)     # Lean error msg+location, and/or judge feedback
    M̃_FL^(i+1) ← LLMRepair(feedback)
return FAILURE
```
- Syntactic feedback = the specific Lean error message + location extracted from diagnostics.
- The data-construction pipeline used the same idea: ~6% (2,337) of NuminaMath FL pairs failed
  type-check and were auto-repaired by Gemini-2.5-Pro, re-verified up to 5×.

---

## 4. Reference hyperparameters (Appendix A.2)

Generator (Kimina-Prover-RL-1.7B, SFT): HF Trainer, per-device batch 8, BF16, 5 epochs,
LR 5e-6, cosine decay, warmup 0.05. Top-5 retrieved FL proofs as in-context demos.
Inference: temperature 0.6, top-p 0.95, pass@k.

Retriever: NL encoder = all-MiniLM-L6-v2 (384-dim) + projection→512; FL encoder = LeanDojo
ByT5 proof-state encoder over a linearized proof-DAG traversal, →512. dropout 0.1, train last
3 NL layers + last 2 FL layers, max tokens 512, symmetric contrastive loss, τ=0.07, AdamW
LR 1e-5, weight decay 0.01, batch 32, 10 epochs, grad-accum 4.

---

## 5. What the harness must implement (mapping to the build)

| Capability | Reuses | New work |
|---|---|---|
| TC check | released `checkLEAN` (needs hardening) | parallel + timeout + warm REPL |
| SC check | the SAME hardened harness, fed the `↔` file | build the equivalence-file builder + bounded-tactic LLM proof synthesizer (≤5 tries) |
| Repair loop | the harness for `syntaxOK` | the NL-equivalence judge, feedback generator, LLM repair call, R_max=5 driver |

Implication confirmed: SC is **not** a separate verifier — it is the type-check harness applied
to a generated `↔` proof. So building a fast, reliable harness unlocks TC, SC, and repair at once.

---

## 6. Open decisions for our project
1. **Which LLM as the equivalence judge / repair model?** Paper uses Gemini-2.5-Pro. We could
   keep it, or use an open model. Note: the judge must NOT be one of the arms (avoid contamination).
2. **Add BEq+ as a deterministic SC cross-check?** Buys reproducibility; good for the eval harness.
3. **Tactic-set enforcement:** prompt-only (paper) vs. hard-parse the generated proof to reject
   disallowed tactics. Hard-parse is more faithful to "bounded" and removes judge wiggle room.
4. **pass@k accounting:** SC numerator counts candidates that are TC AND SC; report both.

Sources: arXiv:2510.15681 §4.3, §5.2, Appendix A.2–A.4. Extracted text scratch:
`_proofbridge_paper.txt` (in working dir).
