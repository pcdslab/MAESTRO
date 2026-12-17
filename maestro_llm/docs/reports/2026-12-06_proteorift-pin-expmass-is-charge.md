# ProteoRift .pin: the `ExpMass` column holds the precursor charge, not a mass

Status: documented, deliberately **not fixed** (user decision, 2026-12-06).

## Where
`desktop_app/src/proteorift/src/atlespredict/postprocess.py`, `generate_percolator_input`:

```python
charge[ch_idx - 1] = 1                         # one-hot charge, from spec_charges
...
spec_mass = spec_charges[l_spec_idx]           # line 63: the CHARGE of the spectrum
pep_mass = pd_dataset.pep_mass_list[pep_ind.item()]
out_row.append(spec_mass)                      # -> ExpMass
out_row.append(pep_mass)                       # -> CalcMass
...
out_row.append(spec_mass - pep_mass)           # -> dM
out_row.append(abs(spec_mass - pep_mass))      # -> absdM
```

`run_search.py:318` passes `spec_dataset.charges` as `spec_charges`. The precursor masses exist in
`spec_dataset.masses` (`specdataset.py:41`, neutral mass `(PEPMASS - PROTON) * CHARGE` from
`preprocess.py:121`) but never reach the `.pin`.

## Evidence (real run)
`workspace/proteorift/runs/2026-12-05_21-20-55/target.pin` (chunk_01, no mods):

```
SpecId      ... SNAP   ExpMass  CalcMass     ... charge-2 ... dM          absdM
target-754  ... 3.46   2        858.4446...  ... 1        ... -856.4446.. 856.4446..
```

`ExpMass` takes only the values 2, 3, 4, 5 (3277/2409/585/67 rows); `CalcMass` is 700–3732 Da. So
`dM = charge - peptide_mass` is about `-CalcMass`, and `absdM` is about `CalcMass`.

## What it affects
- **Percolator features.** Percolator uses all of `SNAP ExpMass CalcMass deltCn deltLCn charge-* dM
  absdM enzInt PepLen` (`percolator.log.txt`). `ExpMass` duplicates the one-hot charge columns, and
  `dM`/`absdM` duplicate `CalcMass`. The real mass-error signal (how close the peptide mass is to the
  precursor mass) is missing. Candidates are already limited to the precursor tolerance window by the
  search itself, so the loss is one weak-to-moderate feature, not a broken result. The size of the
  effect on the number of PSMs at q ≤ 0.01/0.05 has **not been measured**.
- **Target-decoy competition.** Percolator picks the best PSM "per file+scan+expMass". With
  `ExpMass` = charge, that is per scan+charge. Each scan has one charge here, so the grouping is the
  same as with the real mass.
- **Anything that reads `ExpMass`/`dM` from the `.pin` later** (the LLM code sandbox, the user's own
  scripts) gets a charge or a meaningless difference, not a mass or a mass error.
- This is upstream ProteoRift behaviour (the vendored copy matches the published package), so
  published ProteoRift numbers were produced with the same column.

## Options (not done)
**a) Write the real precursor mass.** Pass `spec_dataset.masses` to `generate_percolator_input` next to
`spec_charges` and use it for `ExpMass` (`dM`/`absdM` then become the real mass error).
- Small change in the vendored code (`run_search.py` call + `postprocess.py`).
- Risks: Percolator results change (likely a little better, unmeasured), so all earlier measurements
  (Stage 3, multi-mod Step 4) stop being comparable, and results diverge from upstream ProteoRift.
  Must check the mass units match (`masses` is neutral mass, `pep_mass_list` should be too) before
  trusting `dM`. Needs a before/after run on the drosophila data.

**b) Leave the column, warn the LLM.** Add a line to the ProteoRift result-explanation prompt
(`ollama_client.RESULT_EXPLAIN_SYSTEM_PROMPTS["proteorift"]`) and/or the sandbox analysis prompt:
"in ProteoRift .pin files ExpMass is the precursor charge and dM/absdM are not a mass error".
- Search results stay identical to upstream.
- Risks: it touches the LLM prompts, which the user words deliberately; the model may still ignore
  the note; the user's own scripts are not protected.

**c) (chosen) Leave it and document it** in this report and in `AGENTS.md`.
