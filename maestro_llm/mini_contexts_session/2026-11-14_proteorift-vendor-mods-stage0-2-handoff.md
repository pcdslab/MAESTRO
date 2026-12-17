# Handoff: ProteoRift vendoring + variable modifications, Stages 0-2 done, Stage 3 needs a decision (2026-11-14)

You are reviewing work done in another agent session. Your task: analyze what was done and the measured
results below, and help the user decide how to proceed with **Stage 3** (adding Acetyl N-term, then Phospho
S/T/Y). Do not repeat the measurements unless you find a concrete reason to doubt them. Answer the user in
Russian.

Read first: `AGENTS.md` (repo root, standing rules: no `git add/commit/push`, never run the PyInstaller build,
run `compileall` + the offline tests after every edit, never claim something works without fresh command
output). The original task spec is `desktop_app/docs/prompts/2026-11-14_proteorift_vendor_and_mods.md`
(stages 0-4, decisions already made, out-of-scope list). Read it; this handoff only records what happened
and what changed versus the plan.

Machine: Apple Silicon, 24 GB RAM, macOS, Python 3.12.0 (pyenv), torch 2.8.0 (8 threads). Nothing is
committed. No build was run.

---

## 1. Decisions made with the user during the session (interview, in addition to the spec)

1. Both datasets are run at every stage. The ProteoRift sample dataset is only a smoke test (its FASTA has
   100 peptides for ~34k spectra); quality conclusions are drawn from drosophila only
   (`desktop_app/data/160829_S_HPFG_01_04_dil1_10.mgf` + `drosophila-peptidome.fasta`, 774,103 FASTA
   peptide lines, 17,530 spectra after preprocessing).
2. Device: MPS, like the app. Sample was run twice in Stage 0 to see natural run-to-run variance (result:
   byte-identical, so zero variance). The report must state the device each run actually used.
3. Acetyl N-term limitation is accepted, code is NOT changed: `apply_mod()` in `pepdataset.py` skips
   `"nt"` when `pep[1].islower()`, so peptides starting with `C` (rewritten to `Cc...`) never get the N-term
   acetyl. In drosophila that is 22,863 of 774,103 peptides (~3%). Reason not to fix it: the model was
   trained without two lowercase letters in a row (`read_spectra.py:197`), and `get_docoys()`
   (`re.findall(r"([A-Z][a-z]?)", pep)`) would split such peptides wrongly. Must be listed in the final
   report. `pep[1]` can't raise `IndexError`: the shortest FASTA line in both datasets is 7.
4. Stop threshold for Stage 3b: RSS > 20 GB or wall time > 60 min.
5. Weights/sample data come from the app's own path, `~/Library/Caches/ProteomicsAssistant/huggingface`
   (via `core/bundled_assets.py`; `desktop_app/resources/models` is empty). Not `~/.cache/proteorift` as the
   spec said.
6. Corrections to the spec found while checking it against the code: `postprocess.py` is in
   `src/atlespredict/`, not the package root. `IPython` (`atlesutils/reader.py`) and `wandb`
   (`atlestrain/trainmodel.py`) are imported by the package but not in METADATA; the search path does not
   import them, so they were not added to requirements.

## 2. What went wrong first (important for judging the numbers)

- The agent's first drosophila baseline went through `proteorift_runner.run_proteorift` from its own shell.
  MPS failed while embedding the peptides in SpeCollate's LSTM
  (`specollate_model.py:136`, `RuntimeError: Invalid buffer size: 18.00 GiB`, reproduced with a full
  traceback), and the app logic (`search_common._run_with_mps_fallback`) silently re-ran it on CPU.
- That CPU run took ~150-230 s per embedding batch (16,384 peptides each) and the agent killed it at its own
  60 min command timeout. The agent then wrongly extrapolated "~2 h" and claimed Stage 3b would
  "guaranteed" exceed 60 min.
- Real cause (found by the user): the agent's processes ran at macOS background priority (PRI 4,
  background QoS, ~1 core instead of 8). Those measurements are not representative and were thrown away.
  From then on, **the user runs every measurement in his own terminal** with commands the agent provides.
- Note: in the app, `_run_with_mps_fallback` goes straight to CPU when Ollama holds GPU memory
  (`qwen3:14b` is usually loaded), which is why the user's app runs were CPU and took ~12-16 min. For the MPS
  measurements the user runs `ollama stop qwen3:14b` first.

## 3. Files changed / created

All in `desktop_app/` unless noted.

- `src/proteorift/`: copy of `Professor_Lab_Task/packages/proteorift/` without `__pycache__`
  (`diff -rq` was clean before any edit). Not ignored by `.gitignore` (`git check-ignore` rc=1).
  `packages/` itself was not modified.
- `requirements.txt`: removed `proteorift==1.2.3`; added `scikit-learn==1.6.1`, `huggingface-hub==0.33.4`,
  `progressbar2==4.6.0` (matched `pip3 list`) with a comment that ProteoRift 1.2.3 is vendored in
  `src/proteorift/` (CC BY-NC-ND 4.0).
- `pyproject.toml`: removed `"proteorift>=1.2.3,<1.3"`; added `"scikit-learn>=1.6,<2"`,
  `"huggingface-hub>=0.19,<1"`, `"progressbar2>=4.6,<5"`; `[tool.setuptools.packages.find] include` is now
  `["proteomics_assistant*", "proteorift*"]` (needed for `pip install .`).
- Deleted the empty `desktop_app/output_dir/` (dated Nov 9, created by importing proteorift).
- `scratch/proteorift_measure.py` (gitignored, measurement only): runs the exact app path
  (`proteorift_runner.run_proteorift` / `run_proteorift_sample`, incl. Percolator), wraps (monkeypatches, in
  the script only) `run_atles`, `PeptideDataset`, `runSpeCollateModel`, `run_specollate_par`,
  `run_percolator`, `_preprocess_spectra` to print device + time per step + mod=0/mod=1 counts, and writes
  `summary_<label>.json`. Usage: `python3 proteorift_measure.py <sample|dros> <pip|vendored> <app|cpu|mps> <label>`.
  `pip` puts `src/` at the end of `sys.path` so the old site-packages copy loads; it asserts which copy loaded.
  `cpu|mps` overrides `pick_device` (the app's MPS->CPU fallback still applies).
- `scratch/compare_pins.py` (gitignored): compares two `.pin` files by (SpecId, Peptide) and SNAP diff.
- Unchanged: `proteorift_runner.py`, UI, router, LLM prompts. The pre-existing uncommitted diffs in
  `ollama_client.py`, `workers.py`, `code_sandbox.py`, `ui/main.py`, `tests/test_reliability.py` and the
  untracked `sandbox/mgf_spectra.py`, `sandbox/psm_spectra.py` are from earlier sessions, not this one.

### Current full diff of the vendored copy

`diff -ru packages/proteorift desktop_app/src/proteorift -x __pycache__` → only `search.py`
(`_create_config_file`):

```
[input]   use_mods: False -> True        (Stage 2)
[search]  pep_batch_size: 16384 -> 2048  (Stage 1, requested by the user, NOT in the original spec)
[default] use_mods: False -> True        (Stage 2)
```

`src/atlesconfig/config.py` is still untouched (`Mods = [{"mod_char": "o", "aas": ["M"]}]`, vocab 23).
`num_mods: 1` unchanged.

### Verification after every edit
- `python3 -m compileall -q src scripts run.py` → rc 0
- `python3 -m unittest discover -s tests` → `Ran 95 tests ... OK`
- Import source after Stage 1 (all three point to the vendored copy):
  - `python3 -c "import sys; sys.path.insert(0,'src'); import proteorift; print(proteorift.__file__)"` →
    `.../desktop_app/src/proteorift/__init__.py`
  - script mimicking `run.py`'s `sys.path.insert` → same
  - `proteorift_runner.ProteoRiftSearch.__module__` = `proteorift.search`, `inspect.getfile` →
    `.../desktop_app/src/proteorift/search.py`
- The pip copy is still installed (`pip3 uninstall proteorift` was given to the user but not run, because
  Stage 0 commands need it; uninstalling is recommended after the measurements so PyInstaller can't pick the
  unmodified copy).

## 4. Commands the user ran (from `desktop_app/scratch/`)

```bash
# Stage 0 (pip copy, CPU, unmodified config)
/usr/bin/time -l python3 proteorift_measure.py dros pip cpu s0_dros_cpu 2>&1 | tee log_s0_dros_cpu.txt

# Stage 1 (vendored copy, pep_batch_size 2048, MPS)
ollama stop qwen3:14b
/usr/bin/time -l python3 proteorift_measure.py sample vendored mps s1_sample_mps 2>&1 | tee log_s1_sample_mps.txt
/usr/bin/time -l python3 proteorift_measure.py dros vendored mps s1_dros_mps 2>&1 | tee log_s1_dros_mps.txt

# Stage 2 (vendored, use_mods True, Oxidation M only, MPS)
ollama stop qwen3:14b
/usr/bin/time -l python3 proteorift_measure.py sample vendored mps s2_sample_mps 2>&1 | tee log_s2_sample_mps.txt
/usr/bin/time -l python3 proteorift_measure.py dros vendored mps s2_dros_mps 2>&1 | tee log_s2_dros_mps.txt
```

The Stage 0 sample baseline (2 runs, MPS, pip copy) was run by the agent earlier via a temp script with the
same path; sample is small enough that the background-priority issue only affects time, and both runs were
byte-identical. Logs and `summary_*.json` are in `desktop_app/scratch/`; run folders are in
`~/Library/Application Support/ProteomicsAssistant/workspace/proteorift/runs/`
(S0 sample `2026-11-14_17-40-19`, S0 dros `2026-11-14_20-35-06`, S1 sample `2026-11-14_20-53-24`,
S1 dros `2026-11-14_20-54-26`, S2 sample `2026-11-14_21-07-01`, S2 dros `2026-11-14_21-07-52`;
the user's own app run from Nov 9 is `2026-11-09_00-26-22`).

## 5. Results

### Stage 0 vs Stage 1 equivalence
- S0 dros (CPU, pip) is byte-identical (`cmp`) to the user's app run from Nov 9 (`target.pin`,
  `fdr_summary.json`) → the measurement path equals the app path.
- Sample S1 vs S0: `target.pin`, `decoy.pin`, `fdr_summary.json` byte-identical.
- Dros S1 (MPS, batch 2048) vs S0 (CPU, batch 16384): `fdr_summary.json` identical; `.pin` files have the
  same rows and same (SpecId, Peptide) pairs (51,785 / 51,770), SNAP |diff| max 5.7e-6, median 6e-8
  (float noise CPU vs MPS). Percolator PSM file differs byte-wise, FDR numbers identical.
- `pep_batch_size 2048` removed the MPS `Invalid buffer size` failure; no CPU fallback in any MPS run
  (`final_device: mps`, `cpu_note: null`).

### Metrics table

| Metric | dros S0 (CPU, pip, b=16384) | dros S1 (MPS, vend., b=2048) | dros S2 (MPS, +Ox M) | sample S0 (MPS) | sample S1 (MPS) | sample S2 (MPS) |
|---|---|---|---|---|---|---|
| Target / Decoy peptide DB size | 341,937 / 341,720 | 341,937 / 341,720 | **472,165 / 471,930** (+38%) | 97 / 97 | 97 / 97 | 146 / 146 |
| Model pred mod=0 / mod=1 | 14,295 / 3,235 | 14,295 / 3,235 | 14,295 / 3,235 | 31,135 / 3,200 | 31,135 / 3,200 | 31,135 / 3,200 |
| Target / Decoy PSMS (log) | 41,756 / 41,756 | 41,756 / 41,756 | **51,315 / 51,315** | 27,286 | 27,286 | 29,744 |
| `target.pin` rows | 51,785 | 51,785 | 55,375 | 69 | 69 | 69 |
| `.pin` rows with a mod other than `C[57.02146]` | 0 | 0 | **3,590** (all `M[15.994915]`; decoy also 3,590) | 0 | 0 | 0 |
| Target PSMs after Percolator | 6,002 | 6,002 | 6,753 | 32 | 32 | 32 |
| Confident at q ≤ 0.01 / 0.05 / 0.10 | 0 / 533 / 696 | 0 / 533 / 696 | 0 / **447** / 692 | 0/0/0 | 0/0/0 | 0/0/0 |
| Unique peptides at q ≤ 0.05 | (527 per app summary) | same | 445 | 0 | 0 | 0 |
| Modified PSMs at q ≤ 0.05 | 0 | 0 | **0** | 0 | 0 | 0 |
| Modified target PSMs in Percolator output (any q) | 0 | 0 | 751 (best q = 0.0748) | 0 | 0 | 0 |
| Wall time (`time -l` real) | 655 s | 296 s | 364 s | 217 / 220 s | 62 s | 51 s |
| Max RSS | 17.4 GB | 9.0 GB | 7.7 GB | 4.5 / 6.8 GB | 6.5 GB | 8.2 GB |

q ≤ 0.01 is empty for drosophila at every stage, so q ≤ 0.05 is used for comparison.

### Time per step, drosophila
- S0 CPU: peptide embeddings 290.6 s (target) + 310.7 s (decoy), 21 batches of 16,384, ~14-16 s/it;
  everything else (preprocess 5.7 s, ProteoRift model ~5 s, DB build ~2 s, spectra embeddings ~6 s,
  DB search 2.8 s, Percolator 7.5 s) is small.
- S1 MPS: peptide embeddings 96.6 s + 131.3 s, 167 batches of 2,048 (~0.6-0.8 s/batch).
- S2 MPS: peptide embeddings 156.3 s + 122.8 s, 231 batches of 2,048.
- Peptide embedding time scales with DB size and dominates the run.

### Stage 2 checks
- `percolator_runner._MODIFICATION` (`\[[^\]]*\]`) strips the new mass correctly; real example from the
  Percolator output: `QAAM[15.994915]AHYAQDVFGRGER` → `QAAMAHYAQDVFGRGER`. Unique-peptide counting merges
  modified and unmodified forms.
- Most confident modified PSMs: q = 0.0748 `MMIHQLYTEIM[15.994915]NHLIYTSNYTNSNGQLGRR`,
  q = 0.102 `QAAM[15.994915]AHYAQDVFGRGER`, q = 0.118 `SDYMHGNITQM[15.994915]TVAASNASGTEYIRK`.

## 6. Open question for Stage 3 (what the user wants to agree on)

Stage 2 made the mods flow through end to end (3,590 Ox rows in `.pin`, 3,235 mod=1 spectra now have
candidates), but:
- confident PSMs at q ≤ 0.05 **dropped from 533 to 447**; at q ≤ 0.10 roughly unchanged (696 → 692);
- **no modified PSM passes q ≤ 0.05**;
- DB grew 38% for Oxidation alone. Acetyl N-term would add up to roughly one variant per peptide, and
  Phospho one per S/T/Y (with `num_mods: 1`), so the DB will grow a lot more.

Unverified hypotheses from the agent (nothing was tested):
1. Bigger target+decoy space makes target-decoy FDR stricter (classic search-space inflation).
2. SNAP scores for peptides containing `o` may be weak if SpeCollate was trained with a different token
   order/vocabulary (the known risk in the spec: weights have `embedding.weight` (30, 512), current vocab 23,
   would be 25 after Stage 3; new chars are appended at the end of `AAMass`).
3. Possibly also how ProteoRift's mod=1 bucket and the Percolator features interact (not investigated).

The user wants a second opinion on whether to:
- (a) continue Stage 3a/3b exactly as specified and just measure, or
- (b) first investigate the q ≤ 0.05 drop / zero confident modified PSMs (e.g. compare SNAP score
  distributions of `M[15.994915]` vs unmodified target/decoy PSMs from the S2 `.pin`, or check what
  SpeCollate's embedding rows for the tokens look like), or
- (c) something else.

Constraints for any proposal (from the spec, "Out of scope"): no changes to `proteorift_runner.py`, UI,
router or LLM prompts; no retraining; no changing `vocab_size` or `num_mods`; no mods besides `o`, `a`, `p`;
no refactoring of vendored ProteoRift code beyond the listed constants/config lines; no PyInstaller build.
Measurements are run by the user in his own terminal (MPS, after `ollama stop qwen3:14b`), not by the agent.
