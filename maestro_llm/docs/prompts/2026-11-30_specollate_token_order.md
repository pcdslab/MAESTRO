# Task: find the token order SpeCollate was trained with, then fix `AAMass` (staged)

Read `AGENTS.md` (repo root) first and follow all standing rules (no `git add/commit/push`, never run the
PyInstaller build, run `compileall` + the offline tests after every code edit, never claim something works
without fresh command output). Work stage by stage. **Stop after each stage, report the results (commands +
real output), and wait for my approval before starting the next stage.** If anything below turns out to be
wrong when you check it against the code, stop and ask me (in Russian) instead of guessing.

## Background (already verified, do not re-research)

- SpeCollate turns each peptide letter into a token index in **our** code, not in the model:
  `src/proteorift/src/atlespredict/pepdataset.py:27-28,87`
  (`self.aas = ['_PAD'] + list(config.AAMass.keys())`, `aa2idx`, `pepl = [self.aa2idx[aa] for aa in pep]`).
  The index is computed from `config.AAMass` **at `PeptideDataset.__init__` time**, so reassigning
  `config.AAMass` in-process before the search changes the mapping without editing the package.
- The weights contain no vocabulary: `specollate_model_weights.pt` holds `epoch`, `model_state_dict`,
  `optimizer_state_dict`, `loss`, and the state dict holds only tensors (`module.embedding.weight` (30, 512),
  `module.lstm.*`, `module.linear*`). The HF `config.json` is just `{"model_name": "specollate_model_weights.pt"}`.
  Weights path: `~/Library/Caches/ProteomicsAssistant/huggingface/models--SaeedLab--SpeCollate/snapshots/*/`
  (via `bundled_assets`; do not use `~/.cache/proteorift`).
- Model build and load: `src/proteorift/run_search.py:143,162-174` (`Net(vocab_size=30, embedding_dim=512,
  hidden_lstm_dim=512, lstm_layers=2)`, strip `module.` when not distributed, `eval()`). Embeddings:
  `dbsearch.runSpeCollateModel(loader, model, "specs"|"peps", device)` (`run_search.py:178,185`).
  Score: `SNAP = 1 / pairwise_distances(spec, pep)` (squared L2, `src/atlestrain/process.py:8`,
  `dbsearch.py:351`); higher is better.
- Current `AAMass` order (vocab 25): `_PAD`=0, 20 AAs `A C D E F G H I K L M N P Q R S T V W Y` = 1-20,
  then `o`=21, `c`=22, `a`=23, `p`=24. Indices 25-29 are never used.
- Two commented-out orders exist in `src/proteorift/src/atlesconfig/config.py`:
  - **H1** (inside the live `AAMass`, lines ~39-45): `p, o, h, c, a, r, y, d, t` → `p`=21, `o`=22, `h`=23,
    `c`=24, `a`=25, `r`=26, `y`=27, `d`=28, `t`=29 (exactly fills 30). Also the commented `ModCHAR` line
    `{"15.99": "o", "0.98": "h", "57.02": "c", "42.01": "a", "-17.03": "r", "79.97": "p"}`.
  - **H2** (old block, lines ~7-15): `p, c, o` then `#('r', 'y', 'd', 't', 'h', 'a')` → `p`=21, `c`=22,
    `o`=23, `r`=24, `y`=25, `d`=26, `t`=27, `h`=28, `a`=29.
- Embedding row norms (measured): AAs 1-20 are 3.25-5.56; rows 21-27 are 2.65-5.68 (look trained);
  **rows 28 and 29 are 1.55 and 1.47** (look barely trained). This fits H1 (`d`, `t` are rare mods) better
  than the current order, but it does not prove which letter sits in which row.
- Why it matters: Carbamidomethyl (+57.02146) is a fixed mod applied as a **token**, always, even when the
  upload card says `None`: `pepdataset.py:196` does `line.replace("C", "Cc")` on every FASTA line, and
  `read_spectra.py:60,183` / `pepdataset.py:206` do not count `c` as a variable mod. So a wrong index for `c`
  affects every C-containing peptide even with no variable mods. Any candidate list you build yourself
  (Stage 1 tests 2-4) must apply the same `C`→`Cc` replacement and the same masses as `load_peps`.
- **H0 (no `c` token):** SpeCollate may have been trained with cysteine as plain `C` and +57 only in the
  mass. Test it next to the index hypotheses: drop the `c` letters from the token sequence only (peptide mass
  stays the same, including +57).
- Drosophila baseline (no mods): 0 PSMs at q ≤ 0.01, 533 at q ≤ 0.05; Oxidation PSMs: target beats decoy on the same spectrum in only 49.8% of spectra (coin flip).
- Data: drosophila only, `desktop_app/data/160829_S_HPFG_01_04_dil1_10.mgf` + `drosophila-peptidome.fasta`
  (the ProteoRift sample data is unreliable, do not use it). Existing no-mods drosophila run (current order):
  `~/Library/Application Support/ProteomicsAssistant/workspace/proteorift/runs/2026-11-16_00-32-26/`
  (`target.pin`, `decoy.pin`, `percolator/percolator.target.psms.txt` with `PSMId` = `target-<scan>`,
  `q-value`, `peptide`). Measurement script: `desktop_app/scratch/proteorift_measure.py` (run from
  `desktop_app/scratch/`).
- Your processes run at macOS background priority (`PRI 4`, ~1 core). Short scripts (seconds to a few
  minutes) are fine for you to run. **Full searches are run by me** in my terminal; give me the commands.

## Decisions already made (do not relitigate)

- Stages 1-2 are diagnostics only: no edits in `src/`. All scripts go to `desktop_app/scratch/` (gitignored).
- If an order is confirmed, the fix (Stage 3) is to rewrite `config.AAMass` with **all 9 mod letters** in
  the confirmed order, with masses: `p` 79.966331, `o` 15.994915, `h` 0.984016, `c` 57.02146, `a` 42.010565,
  `r` -17.026549, `y` 43.005814, `d` -18.010565, `t` 26.01565 (vocab = 30). `Mods` keeps only `o`, `a`, `p`;
  the other letters are unused but hold their indices. Add the matching `ModCHAR` entries only for letters
  whose keys don't collide (keep `mod_repl` working). This replaces the earlier decision "do not add h, r, y,
  d, t".
- Dataset: drosophila only.
- If H0 wins, the fix is different (do not add the 9 letters): stop and ask me before Stage 3.

---

## Stage 1: offline diagnostics (you run them, no code changes)

Write `scratch/token_order_probe.py`. It loads the SpeCollate model exactly as `run_search.py` does (CPU is
fine), embeds spectra and peptides with `runSpeCollateModel`, and computes SNAP. Preprocess the drosophila MGF
once with `read_spectra.preprocess_mgfs_unlabelled` into a scratch folder and reuse it (needs a config file:
reuse `ProteoRiftSearch._create_config_file`, as `search.py` does).

1. **Embedding geometry.** For rows 0-29 print norm, std and the 3 nearest rows by cosine. Check whether
   the rows of H1/H2 mod letters land near their base residues (e.g. `o` near `M`, `p` near `S/T/Y`, `c` near
   `C`). Report as a table; treat it as weak evidence only.
2. **Rescoring test, `c`.** Take target PSMs from the existing no-mods run with q ≤ 0.05 (scan from
   `PSMId`). Split into peptides **with** `C` and **without** `C`. For every C-peptide and each candidate
   index k in 21-29, encode `c` as k (everything else unchanged), plus H0 (no `c` token), and compute SNAP against its own spectrum.
   Also score a control set: the same spectra against their decoy peptide from `decoy.pin`, under each k.
   Report per k: median SNAP, and % of spectra where target SNAP > decoy SNAP.
   **Bias warning:** these PSMs were selected with `c`=22, so k=22 is favoured. Say how big this bias could
   be, and do not decide on this test alone.
3. **Unbiased test, `c`.** For all spectra (or a fixed random subset of ≥ 3,000, same seed for all k),
   take the candidates from the FASTA within 10 ppm (`get_search_mask` logic; no mods), encode `c` as each
   k in 21-29 (current and H2 put `c` at 22, H1 at 24) plus H0, and count per
   k how often the top-1 candidate is a target vs its reversed decoy (`get_docoys` logic). The correct k
   should give clearly more target wins. If this is too slow for your priority, make the subset smaller
   and say so.
4. **Rescoring test, `o` and `p`.** Repeat test 3 for spectra predicted `mod=1` (from `run_atles`),
   with Oxidation on M encoded as each k in 21-29 (and Phospho on S/T/Y the same way). Expect weaker signal;
   report it anyway.
5. Report a short conclusion: which order (current, H1, H2, H0, or none) the evidence supports, with numbers,
   and what is still uncertain. Do not change any code.

## Stage 2: full searches with the candidate orders (I run them)

1. Extend `scratch/proteorift_measure.py` with an optional `--order current|h1|h2|h0` flag that reassigns
   `proteorift.src.atlesconfig.config.AAMass` in-process **before** the search (same masses, new key order,
   all 9 letters for h1/h2). For `h0`, keep the current `AAMass` and monkeypatch
   `PeptideDataset.__getitem__` in-process to drop `c` from the sequence before tokenizing (masses untouched). Print the resulting `aa2idx` for `o`, `c`, `a`, `p` in the summary. Leave the
   package files untouched. Update the usage docstring.
2. Give me the commands (from `desktop_app/scratch/`, after `ollama stop qwen3:14b`, device `app`):
   - drosophila: `none` × `current`, `h1`, `h2`, `h0`;
   - drosophila: `oxidation` with the winning order only (after I paste the first results).
3. When I paste the output, report a table: order, mods, DB size, device, time, PSMs at q ≤ 0.01 / 0.05 /
   0.1, unique peptides, % target-beats-decoy (top-1, same spectrum), and for `oxidation` the number of
   modified PSMs at q ≤ 0.05. `current` + `none` must reproduce 533 at q ≤ 0.05; if not, explain why.

## Stage 3: apply the fix (only after my approval)

1. In `src/proteorift/src/atlesconfig/config.py`, rewrite `AAMass` in the confirmed order with all 9 mod
   letters and the masses listed in Decisions. Update `ModCHAR` as decided. Keep `Mods` = `o`, `a`, `p`.
   Keep the old commented lines; add one comment saying where the order comes from (this task + date).
2. One-off check: `len(['_PAD'] + list(AAMass)) == 30` and print `aa2idx` for `o`, `c`, `a`, `p`.
3. Check that nothing else depends on the old order or on vocab 25: the tests in `tests/test_shared_helpers.py`
   (`ProteoRiftSearch` / `config.Mods` tests), `postprocess.py` (`config.AAMass[aa]` for `.pin` masses),
   `read_spectra.mod_repl`, `get_docoys`. Update tests only where they hard-code the old order.
4. `compileall` + tests. Show the diff.
5. Give me commands to re-run drosophila `none`, `oxidation`, `acetyl`, `phospho` with the app path
   (no `--order` flag) and compare with the 2026-11-16 table: none 533, oxidation 447, acetyl 488,
   phospho 449 at q ≤ 0.05.

## Stage 4: docs and final report

1. Update `AGENTS.md` (keep `.claude/CLAUDE.md` consistent) in one line: the `AAMass` token order must match
   SpeCollate training (confirmed order + how), vocab is 30/30, never reorder it.
2. Final report in Russian: the evidence from Stage 1, the Stage 2/3 tables, the diff, what is still
   unverified, and whether the question "which token order was used for training" still needs to go to the lab.

## Out of scope

- No retraining or fine-tuning, no changes to `vocab_size`, weights, or `num_mods`.
- No new mods in `Mods` (only `o`, `a`, `p` stay selectable), no UI changes.
- No fix of `postprocess.py:63` (`ExpMass` = charge).
- No changes outside `src/proteorift/src/atlesconfig/config.py` (and tests if needed) in Stage 3.
- No PyInstaller build, no `git add/commit/push`.
