# Task: let the user choose ProteoRift variable modifications in the UI (staged)

Read `AGENTS.md` (repo root) first and follow all standing rules (no `git add/commit/push`, never run the
PyInstaller build, run `compileall` + the offline tests after every edit, never claim something works without
fresh command output). Work stage by stage. **Stop after each stage, report the results (commands + real
output), and wait for my approval before starting the next stage.** If anything below turns out to be
wrong when you check it against the code, stop and ask me (in Russian) instead of guessing.

This task follows `desktop_app/docs/prompts/2026-11-14_proteorift_vendor_and_mods.md` (vendoring + mods in
the engine). Read it and `desktop_app/mini_contexts_session/2026-11-14_proteorift-vendor-mods-stage0-2-handoff.md`.
That task explicitly kept the UI out of scope; this one adds it.

## Background (already verified, do not re-research)

- ProteoRift is vendored in `desktop_app/src/proteorift/` (loaded instead of the pip copy because `run.py`
  puts `src/` first). Edit only this copy, never `Professor_Lab_Task/packages/` or `site-packages`.
- Today the mods are hard-wired ON for every ProteoRift run, and the user cannot turn them off:
  - `src/proteorift/search.py` `_create_config_file` writes `use_mods: True` in `[input]` and `[default]`,
    `num_mods: 1`, `pep_batch_size: 2048` (the 2048 fixes the MPS `Invalid buffer size: 18.00 GiB`; keep it).
  - `src/proteorift/src/atlesconfig/config.py` holds the module-level list `Mods` (currently `o` on `M` and
    `a` on `nt`; `p` on `S/T/Y` is being added by Stage 3b of the previous task).
  - `src/proteorift/src/atlespredict/pepdataset.py` `load_peps()` reads `use_mods` from the config file and
    the list `config.Mods` **at call time**: `add_mods(line, config.Mods, num_mods) if use_mods else [line]`.
    So the selected mods can be set per run by assigning `config.Mods` before the search and setting
    `use_mods` in the generated config file. `config.Mods` is process-global; this is acceptable because
    the app runs one search at a time.
- `config.AAMass` must keep **all** mod letters (`o`, `c`, `a`, `p`) regardless of what the user selects: it
  defines the SpeCollate token indices (`pepdataset.aa2idx = ['_PAD'] + list(AAMass)`), and the vocab must
  stay the same between runs and ≤ 30 (`embedding.weight` (30, 512)). Never filter `AAMass` or `ModCHAR`.
- Measured on drosophila (`desktop_app/data/160829_S_HPFG_01_04_dil1_10.mgf` + `drosophila-peptidome.fasta`):
  - confident target PSMs at q ≤ 0.05: no mods **533**, Oxidation only **447** (q ≤ 0.01 = 0 in both).
  - peptide DB size: no mods 341,937; `o` 472,165; `o+a` 802,140; `o+a+p` 1,746,126 (5.1×). Search time grows
    roughly with DB size. That is why mods must be **off by default**.
  - With several mods at once (`o+a`, `o+a+p`) the search runs out of GPU memory on my machine (checked with
    another agent). One mod at a time, DB size is: `o` only 472,165 (1.4×), `a` only 671,912 (2.0×), `p` only
    1,285,923 (3.8×). **Only one mod per run is allowed.**
- How ProteoRift parameters reach the engine today:
  - `ui/widgets.py` `UploadCard` (`__init__` options `show_params`, `tolerance_default`, `show_charge`;
    `_build_params_section()` builds a "Search settings" grid; `search_params()` returns
    `precursor_tolerance`, `precursor_tolerance_type` and, only if `show_charge`, `charge`; `_set_running()`
    enables/disables `tolerance_spin` and `charge_spin`). `run_requested` / `sample_requested` emit
    `search_params()` for both "Run search" and "Run with sample data instead".
  - `ui/main.py`: `_UPLOAD_CARD_OPTIONS["proteorift"] = {"tolerance_default": ..., "show_charge": False}`; the
    card is built with `UploadCard(ENGINE_NAMES[engine], show_params=True, **_UPLOAD_CARD_OPTIONS.get(engine, {}))`.
    The params go unchanged through `_on_run_requested` / `_start_search` / `_on_sample_requested` to
    `run_proteorift(mgf, fasta, search_params)` / `run_proteorift_sample(search_params)`.
  - `search/proteorift_runner.py`: `params = merge_params(DEFAULT_SEARCH_PARAMS, search_params)`;
    `_make_searcher(device, params)` builds `ProteoRiftSearch(precursor_tolerance=..., precursor_tolerance_type=...,
    charge=..., length_filter=True, device=..., cache_dir=...)`. Both the user-file run and the sample run go
    through `ProteoRiftSearch.search()`. `finish_run()` stores `result["search_params"] = params`, and
    `main.py` sends the whole result JSON to the LLM for the explanation, so the selected mods will appear
    there automatically (no prompt changes needed).
- `QComboBox` is already used and styled in the UI (see the comment in `UploadCard.__init__` about its popup).
- Tests: `tests/test_reliability.py` replaces `proteorift_runner` with a stub module whose
  `DEFAULT_SEARCH_PARAMS = {"precursor_tolerance": 10.0}` before importing `ui.main`, so the UI must not import
  new symbols from `proteorift_runner`. `tests/test_shared_helpers.py` has `SpeCollateRunnerTests` (real runner,
  engine mocked); there is no equivalent for ProteoRift yet.

## Decisions already made (do not relitigate)

- **One mod per run at most** (several at once run out of GPU memory, see Background).
- UI: one `QComboBox` "Variable modification" in the ProteoRift upload card only, in the "Search settings"
  section, next to / under the tolerance, with the items `None`, `Oxidation (M)`, `Acetyl (N-term)`,
  `Phospho (S/T/Y)`. **Default: `None`.** No checkboxes, no table, no custom masses, no other mods.
  SpeCollate's card does not change.
- The combo box tooltip lists the mass and the Unimod id of each mod: Oxidation +15.994915 on M (Unimod #35),
  Acetyl +42.010565 on the peptide N-terminus (Unimod #1), Phospho +79.966331 on S/T/Y (Unimod #21). It also
  says that a mod makes the peptide database larger and the search slower (Phospho the most, ~3.8×), and that
  only one mod can be searched per run.
- The selected mod applies to both "Run search" and "Run with sample data instead" (same `search_params`).
- `search_params` key: `"mods"`, a list with **zero or one** name from `"oxidation"`, `"acetyl"`, `"phospho"`.
  `None` selected = `[]`. `proteorift_runner.DEFAULT_SEARCH_PARAMS` gets `"mods": []`. It stays a list (not a
  single string) so the engine API needs no change if more mods per run are allowed later; do not build
  anything else for that now.
- Name → letter mapping (`oxidation`→`o`, `acetyl`→`a`, `phospho`→`p`) lives in `proteorift_runner.py`. An
  unknown name **or more than one mod** returns the usual `empty_result(...)` error, never raises.
- Vendored `ProteoRiftSearch.__init__` gets one new argument `mods: Optional[list] = None` (list of mod
  letters). `None` or `[]` = no mods, i.e. upstream's original behavior.
- `num_mods: 1`, `pep_batch_size: 2048`, `AAMass`, `ModCHAR` stay as they are.
- `num_mods`, the bug at `postprocess.py:63` (`ExpMass` = charge) and the mod-quality question are not part of
  this task.

---

## Stage 0: preconditions (no code changes)

1. Confirm the previous task's Stage 3b is done in the vendored copy: `config.AAMass` contains `o`, `c`, `a`,
   `p` (in that order, after the 20 amino acids), `ModCHAR` contains `15.99`, `57.02`, `42.01`, `79.97`, and
   `Mods` contains exactly the three entries `o`/`["M"]`, `a`/`["nt"]`, `p`/`["S","T","Y"]`. Show the lines.
   **If `p` is missing, stop and ask me.** Do not add it yourself.
2. One-off check (not in the package): `len(['_PAD'] + list(config.AAMass)) <= 30` and print the value
   (expected 25).
3. Show the current `use_mods`, `num_mods`, `pep_batch_size` lines in `search.py`.
4. Run `compileall` + the tests and report the baseline test count.

## Stage 1: engine side (vendored `search.py` + `proteorift_runner.py`)

1. `src/proteorift/search.py`:
   - `ProteoRiftSearch.__init__`: add `mods: Optional[list] = None` (document it in the docstring as "mod
     letters from config.Mods, e.g. ['o', 'p']; None/[] = no variable mods"). Store it as a list.
     If a letter is not a `mod_char` in `config.Mods`, raise `ValueError` right in `__init__`.
   - `_create_config_file`: write `use_mods: {bool(self.mods)}` in both `[input]` and `[default]` instead of the
     hard-coded `True`. Nothing else in the config text changes.
   - Selecting the mods: for the duration of a search, set `config.Mods` to the entries of the full list whose
     `mod_char` is in `self.mods` (keep the order of the full list), and restore the full list in `finally`, so
     an exception never leaves the process with a reduced list. Do this in `search()` and in the
     preprocessed branch of `search_with_sample_data()` (its other branch calls `search()`). Take the full list
     from `config.Mods` once at import time of `search.py` (a module-level copy), not from a second hard-coded
     list. Keep this minimal: one small private helper or two `try/finally` blocks, whichever is shorter.
   - Do not touch anything else in the vendored package.
2. `src/proteomics_assistant/search/proteorift_runner.py`:
   - Add the name → letter mapping (`oxidation`/`acetyl`/`phospho` → `o`/`a`/`p`) and `"mods": []` to
     `DEFAULT_SEARCH_PARAMS`. Update the comment above `DEFAULT_SEARCH_PARAMS` (it currently says only the
     tolerance is shown in the UI).
   - In `run_proteorift` and `run_proteorift_sample`, an unknown mod name or more than one mod returns
     `empty_result(...)` with a clear error, before any run folder is created.
   - `_make_searcher` passes `mods=[letters...]` to `ProteoRiftSearch`.
   - Keep the result contract unchanged; `result["search_params"]["mods"]` will hold the names.
3. Offline tests in `tests/test_shared_helpers.py`, next to `SpeCollateRunnerTests`, in the same style
   (skip if `proteorift_runner` can't be imported; mock `_run_with_mps_fallback` and `ProteoRiftSearch` so no
   model runs):
   - default params: `ProteoRiftSearch` gets `mods=[]`, and `result["search_params"]["mods"] == []`;
   - `{"mods": ["phospho"]}` → `mods=["p"]`;
   - an unknown name, and `{"mods": ["oxidation", "acetyl"]}` (two mods) → `success` is False,
     `ProteoRiftSearch` was never constructed.
   - For the vendored `search.py`: a test that `_create_config_file` writes `use_mods: False` for `mods=None`
     and `use_mods: True` for `mods=["o"]` (set `searcher.model_paths` first so no download happens), that
     `ValueError` is raised for an unknown letter, and that `config.Mods` is the full list again after a
     `search()` whose inner run raises (mock `run_search.run_specollate_par` / the preprocessing step and
     check what `config.Mods` was during the call). Importing `proteorift` loads torch; that is acceptable,
     but skip the class if the import fails, and delete any `output_dir/` that appears in the cwd.
4. `compileall` + tests. Show the diff of the two source files.

## Stage 2: UI (`UploadCard` + `main.py`)

1. `ui/widgets.py` `UploadCard`:
   - New `__init__` option `show_mods: bool = False` (document it in the docstring next to `show_charge`).
   - In `_build_params_section()`, when `show_mods`, add a "Variable modification" field with a `QComboBox`
     (`None` selected, tooltip as decided) to the existing fields list, the same way "Max charge" is added.
     No new helper classes.
   - The (key, label) list is a class constant on `UploadCard` (`None` = key `None`, not shown in params). The
     keys must equal the names the runner accepts. Add a test that checks this (see 4); do not import the
     runner in `widgets.py`. Store the key as the item's user data (`addItem(label, key)`).
   - `search_params()`: when `show_mods`, add `"mods": []` for `None`, otherwise `"mods": [selected key]`.
     When `show_mods` is False, there is no `"mods"` key (same rule as `charge`).
   - `_set_running()`: enable/disable the combo box together with `tolerance_spin` / `charge_spin`.
2. `ui/main.py`: add `"show_mods": True` to `_UPLOAD_CARD_OPTIONS["proteorift"]` and update its comment. No
   other changes in `main.py`.
3. Do not change `ui/theme.py` (the combo box is already styled). Take an offscreen screenshot of the
   ProteoRift card in both themes (`QWidget.grab().save(...)` into `desktop_app/scratch/`) and show me the
   paths.
4. Offline tests in `tests/test_reliability.py` (real widgets, offscreen Qt), following the existing card tests:
   - a ProteoRift card (`show_mods=True`): `None` is selected and `search_params()["mods"] == []`; after
     selecting Phospho → `["phospho"]`; the combo box is disabled while running and re-enabled after
     `_set_running(False)`;
   - a SpeCollate card (default options): no mod combo box, no `"mods"` key;
   - the card keys equal the runner's accepted names (import the real `proteorift_runner` inside that test
     only, and skip it if the import fails; remember the module is stubbed during this file's import);
   - one end-to-end check through `MainWindow`: clicking "Run with sample data instead" on a ProteoRift card
     with Acetyl selected passes `{"mods": ["acetyl"], ...}` to the (stubbed) `run_proteorift_sample`.
5. `compileall` + tests. Show the diff.

## Stage 3: real runs (I run them in my terminal)

Do not run long searches yourself: your processes run at macOS background priority (`PRI 4`, ~1 core), so the
timings would be wrong. Prepare everything and give me copyable commands.

1. Extend `desktop_app/scratch/proteorift_measure.py` (scratch, not part of the app) with an optional 5th
   argument: one mod name (`none` or empty = `[]`), passed as
   `search_params={"mods": [...]}` to `run_proteorift` / `run_proteorift_sample`. Print the mods and the
   `Target/Decoy Peptide Dataset Size` in the summary. Update the usage docstring.
2. Give me the commands (run from `desktop_app/scratch/`, as in the previous task's handoff:
   `cd desktop_app/scratch && /usr/bin/time -l python3 proteorift_measure.py ... 2>&1 | tee log_<label>.txt`, so
   `summary_*.json`, the logs and any `output_dir/` stay in the gitignored `scratch/`; after
   `ollama stop qwen3:14b`, device `app`) for:
   - sample, `none`; sample, `oxidation`;
   - drosophila, `none` → must match the earlier no-mods run (DB 341,937, 533 at q ≤ 0.05);
   - drosophila, `oxidation` → must match Stage 2 of the previous task (DB 472,165, 447 at q ≤ 0.05);
   - drosophila, `acetyl` → DB expected 671,912;
   - drosophila, `phospho` → DB expected 1,285,923 (the biggest one); report time, device and memory.
   For every run, the summary must show whether it stayed on MPS or fell back to CPU (and the `cpu_note`).
   If even a single mod runs out of GPU memory, stop and report; do not add workarounds and do not change
   `pep_batch_size`. I will paste the output back. If the numbers differ from the expected ones, explain why from the logs;
   do not change code to make them match.
3. Give me a short manual UI checklist for `python3 run.py`: open a ProteoRift card, check that the mod is
   `None` by default and the combo box is disabled while a search runs, run the sample with one mod, and confirm that
   `search_params.mods` appears in the result the LLM explains.

## Stage 4: docs and final report

1. Update `AGENTS.md` (keep `.claude/CLAUDE.md` consistent) in one or two lines: ProteoRift variable mods are
   chosen per run in the upload card (at most one, `None` by default, because several at once run out of GPU
   memory), passed as `search_params["mods"]` →
   `ProteoRiftSearch(mods=...)`, which sets `use_mods` and `config.Mods` for that run only; `AAMass` always keeps
   all letters.
2. Final report in Russian: what changed (file list + full diff of the app code and of
   `diff -ru packages/proteorift desktop_app/src/proteorift -x __pycache__`), the Stage 3 table, test count
   before/after, the screenshots, and open points (the process-global `config.Mods`; Acetyl not applied to
   peptides starting with `C`, a known accepted limitation; search time grows with the number of mods).

## Out of scope

- No changes to `AAMass`, `ModCHAR`, `num_mods`, `vocab_size`, or the list of available mods.
- No custom/user-defined modifications, no mod table, no saving the choice in `settings.ini`.
- No searching several mods in one run, and no automatic "one run per mod, then merge" pipeline.
- No changes to SpeCollate, the router, the LLM prompts, `percolator_runner.py`, or `search_common.py`.
- No fix of `postprocess.py:63` (`ExpMass`), no work on mod scoring quality.
- No refactoring of the vendored ProteoRift code beyond the listed lines in `search.py`.
- No PyInstaller build, no `git add/commit/push`.
