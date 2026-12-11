# Task: vendor ProteoRift into the app and enable variable modifications (staged)

Read `AGENTS.md` (repo root) first and follow all standing rules (no `git add/commit/push`, never run the
PyInstaller build, run `compileall` + the offline tests after every edit, never claim something works without
fresh command output). Work stage by stage. **Stop after each stage, report the results (commands + real
output), and wait for my approval before starting the next stage.** If anything below turns out to be
wrong when you check it against the code, stop and ask me (in Russian) instead of guessing.

## Background (already verified, do not re-research)

- `Professor_Lab_Task/packages/` was created with `pip install proteorift --target .`. It is a full Python
  environment (torch 2.15, numpy 2.5, pandas 3.1, ...) that does NOT match our pinned versions. **Only the
  `packages/proteorift/` folder is relevant.** Do not modify or delete anything in `packages/`.
- `packages/proteorift/` is byte-for-byte identical to the installed pip package
  `~/.pyenv/versions/3.12.0/lib/python3.12/site-packages/proteorift` (v1.2.3, checked with `diff -rq`).
- The app currently imports ProteoRift from `site-packages` via
  `desktop_app/src/proteomics_assistant/search/proteorift_runner.py` (`from proteorift import ProteoRiftSearch`).
  That runner is our wrapper (bundled weights, MPS fallback). **Keep it unchanged.**
- The vendored package uses absolute imports (`from proteorift.src.atlesconfig import config`), so the folder
  must be named exactly `proteorift` and must sit directly on `sys.path`.
- How modifications flow through ProteoRift (all paths relative to the package root):
  - The ProteoRift model (`run_search.run_atles`) predicts per spectrum: length, missed cleavages and a
    **binary** "modified / not modified" flag (`linear_mod_2` has 2 outputs). It does NOT predict which mod.
    This does not depend on `use_mods`.
  - `src/atlespredict/pepdataset.py` `load_peps()` builds the peptide DB from FASTA. Only when
    `[input] use_mods` is True does it call `add_mods(line, config.Mods, num_mods)`, which inserts a
    lowercase mod char after the residue (`M` -> `Mo`; `"nt"` = N-terminus, `"ct"` = C-terminus).
    `C` is always rewritten to `Cc` (fixed carbamidomethyl, not counted as "modified").
  - `run_search.py` buckets spectra and peptides by key `len-clv-mod` (lines ~203-228) and only searches
    matching buckets (~249-252). With `use_mods: False` every peptide has `mod=0`, so every spectrum the model
    flags as `mod=1` has zero candidates and is silently dropped.
  - Every mod char must exist in `config.AAMass`. It gives the mass (`simulatespectra.get_pep_mass`,
    `postprocess` writes `X[mass]` into the `.pin`) and the token index for SpeCollate
    (`pepdataset.aa2idx = ['_PAD'] + list(AAMass.keys())`).
  - `config.ModCHAR` is only used by `mod_repl()` for *labelled* MGF (`SEQ=` lines). The app's search path uses
    `read_spectra.preprocess_mgfs_unlabelled`, which does not use it. Keep it consistent anyway.
  - `config.ModMass` is not used anywhere (reference only).
- **Hard limit:** SpeCollate weights (`~/.cache/proteorift/models--SaeedLab--SpeCollate/.../specollate_model_weights.pt`)
  have `embedding.weight` of shape **(30, 512)**, and `run_search.py` builds `Net(vocab_size=30, ...)`. Current
  vocab = `_PAD` + 20 AAs + `o` + `c` = 23. After this task it will be 25 (adding `p`, `a`). Never exceed 30.
- **Known unverified risk:** we don't know the token order SpeCollate was trained with
  (30 = 1 + 20 + 9 matches the commented-out list `p,o,h,c,a,r,y,d,t`). New chars are therefore appended at the
  END of `AAMass`, so existing indices stay as they are. The search may run fine while results are wrong
  without any error, which is why the staged measurements below exist. Mention this risk in the final report.

## Decisions already made (do not relitigate)

- Vendor location: `desktop_app/src/proteorift/` (already on `sys.path` via `run.py`; the `.spec` uses
  `pathex=['src']` and `collect_all('proteorift')`).
- Do NOT `pip uninstall` anything yourself. Verify which copy is imported and give me the command to run.
- Remove `proteorift` from `requirements.txt` and `pyproject.toml` and add its direct dependencies instead.
- Modifications in `Mods` (and nothing else), matching Unimod:
  - `o` Oxidation +15.994915 on `M` (Unimod #35), already present
  - `p` Phospho +79.966331 on `S`, `T`, `Y` (Unimod #21)
  - `a` Acetyl +42.010565 on N-terminus `nt` (Unimod #1)
- `AAMass`: add only `p` (79.966331) and `a` (42.010565), appended after `o` and `c`. Leave `h, r, y, d, t`
  commented out. Do not touch `ModMass`.
- `ModCHAR`: add `"79.97": "p"` and `"42.01": "a"` (keys are `str(round(mass, 2))`, see `mod_repl`).
- `num_mods: 1` stays as is (at most one variable mod per peptide).
- Add mods one at a time with measurements (Stage 3).
- Test data: both the ProteoRift sample dataset (`search_with_sample_data`, cached in `~/.cache/proteorift`) and
  our own data in `desktop_app/data/` (`160829_S_HPFG_01_04_dil1_10.mgf` + `drosophila-peptidome.fasta`).

---

## Stage 0: baseline (no code changes)

1. From `desktop_app/`, run `python3 -c "import sys; sys.path.insert(0,'src'); import proteorift; print(proteorift.__file__)"`
   and record which copy loads (it is expected to be `site-packages` today).
2. Run a baseline search with the current, unmodified setup on **both** datasets, through the same code path the
   app uses (`proteorift_runner.run_proteorift` / `run_proteorift_sample`, which also runs Percolator).
   For each dataset, record:
   - `Target/Decoy Peptide Dataset Size` from the log
   - how many spectra the model predicts as `mod=1` vs `mod=0` (count `pred_mods`; a temporary print or a small
     separate script is fine; do not leave debug code in the package)
   - `Target PSMS` / `Decoy PSMS` from the log
   - wall-clock time
   - confident target PSMs and unique peptides at q <= 0.01 (from the Percolator summary)
   - number of `.pin` rows whose `Peptide` contains `[` other than `C[57.02146]`
3. Report a table. These are the numbers to compare against later.

## Stage 1: vendor the package (behavior must not change)

1. Copy `Professor_Lab_Task/packages/proteorift/` to `desktop_app/src/proteorift/` without `__pycache__`.
   Do not change any file content in this stage.
2. Check that `desktop_app/.gitignore` doesn't ignore the new folder.
3. `requirements.txt`: remove `proteorift==1.2.3` and add its direct deps (from
   `packages/proteorift-1.2.3.dist-info/METADATA`) that aren't already listed, pinned to the versions
   installed in my env: `scikit-learn==1.6.1`, `huggingface-hub==0.33.4`, `progressbar2==4.6.0`
   (re-check them with `pip3 list`). Add a short comment saying ProteoRift 1.2.3 is vendored in
   `src/proteorift/` (CC BY-NC-ND 4.0).
4. `pyproject.toml`: remove `"proteorift>=1.2.3,<1.3"` and add `scikit-learn`, `huggingface-hub` and
   `progressbar2` with ranges in the same style as the existing ones. `[tool.setuptools.packages.find]`
   includes only `proteomics_assistant*`. Tell me whether `proteorift*` must be added there too (it does for
   `pip install .`), and add it if so.
5. Verify the import source in three ways and show the output:
   - from `desktop_app/`: `python3 -c "import sys; sys.path.insert(0,'src'); import proteorift; print(proteorift.__file__)"`
   - the same through `run.py`'s path setup (e.g. a one-off script that mimics `run.py`'s `sys.path.insert`)
   - from inside `proteorift_runner` (`ProteoRiftSearch.__module__` / `inspect.getfile`)
   All three must point to `desktop_app/src/proteorift/...`.
6. Give me (do not run) the copyable command to remove the now-unused pip copy:
   `pip3 uninstall proteorift`, and explain that `collect_all('proteorift')` in the `.spec` should then pick up
   the vendored copy. Do not run the build.
7. `python3 -m compileall -q src scripts run.py` and `python3 -m unittest discover -s tests -v`.
8. Re-run the Stage 0 baseline on the sample dataset. The numbers must match Stage 0 (same code). Report any
   difference.
9. Delete any `output_dir/` created in the cwd by importing proteorift (see `AGENTS.md`).

## Stage 2: turn on `use_mods` with the existing Oxidation only

Edit only `desktop_app/src/proteorift/` (the vendored copy), never `packages/` or `site-packages`.

1. `search.py` `_create_config_file`: set `use_mods: True` in both `[input]` and `[default]`. Leave
   `num_mods: 1` unchanged.
2. `config.py`: no changes yet (`Mods` already contains `{"mod_char": "o", "aas": ["M"]}`).
3. compileall + tests.
4. Run both datasets and report the same metrics as Stage 0, plus the number of `.pin` peptides containing
   `M[15.994915]`. Explain the deltas vs Stage 0 (DB size, how many `mod=1` spectra now have candidates,
   PSMs at q <= 0.01, time).
5. Confirm that `percolator_runner._MODIFICATION` (`\[[^\]]*\]`) still strips the new bracketed masses
   correctly when counting unique peptides (read the code and show one real example from the `.pin`).

## Stage 3: add Acetyl, then Phospho (one at a time)

`config.py` in the vendored copy:

**3a: Acetyl N-term**
- `AAMass`: append `("a", 42.010565)` after `("c", 57.02146)`.
- `ModCHAR`: add `("42.01", "a")`.
- `Mods`: add `{"mod_char": "a", "aas": ["nt"]}`.
- Before running, read `apply_mod()` in `pepdataset.py` and confirm how `"nt"` behaves: it inserts the char
  after `pep[0]`, so the N-term mod is attached to the first residue, which is correct for the mass. Check that
  `pep[1]` can't raise `IndexError` (peptides are at least `min_pep_len` long, but FASTA lines aren't
  peptides yet, so check). Also check that the decoy generator in `get_docoys()`
  (`re.findall(r"([A-Z][a-z]?)", pep)`) keeps `Xa` as one unit, and that `Cc` + a mod never produces two
  lowercase letters after one residue. Report what you find before running.
- Assert in a quick one-off check (not in the package) that `len(['_PAD'] + list(AAMass)) <= 30`.
- compileall + tests, run both datasets, report the metrics against Stage 2.

**3b: Phospho S/T/Y**
- `AAMass`: append `("p", 79.966331)` after `a`.
- `ModCHAR`: add `("79.97", "p")`.
- `Mods`: add `{"mod_char": "p", "aas": ["S", "T", "Y"]}`.
- Vocab must now be 25. Assert it again.
- compileall + tests, run both datasets, report the metrics against Stage 3a. Watch memory and time on
  MPS/CPU. If the run fails or memory explodes, stop and report; don't add workarounds.

Keep the existing comment style in `config.py`. Don't remove the commented-out entries for `h, r, y, d, t`.

## Stage 4: docs and final report

1. Update `AGENTS.md` (and keep `.claude/CLAUDE.md` consistent): ProteoRift is now vendored in
   `desktop_app/src/proteorift/`, isn't a pip dependency anymore, and has variable mods `o` (M), `a` (N-term),
   `p` (S/T/Y) with `num_mods=1`. Also note the vocab limit of 30 (now 25 used) and the unknown training token
   order.
2. Final report (write it in Russian for me):
   - the metrics table for all stages and both datasets
   - the full diff of `src/proteorift/` vs `packages/proteorift/`
     (`diff -ru packages/proteorift desktop_app/src/proteorift -x __pycache__`)
   - risks and open questions: training token order of SpeCollate; the CC BY-NC-ND 4.0 license (the "ND" part
     means a modified copy must not be distributed outside the lab); peptide DB growth; the fact that
     `config.Mods` is process-global
   - the copyable commands I still need to run (`pip3 uninstall proteorift`, git commands)

## Out of scope

- No changes to `proteorift_runner.py`, the UI, the router, or the LLM prompts.
- No retraining, no changing `vocab_size`, no changing `num_mods`, no new mods besides `o`, `a`, `p`.
- No refactoring of the vendored ProteoRift code beyond the listed constants/config lines.
- No PyInstaller build.
