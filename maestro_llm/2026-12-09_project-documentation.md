# Proteomics Assistant SaeedLab — Project Documentation (2026-12-09)

This doc describes the app as the code stands at commit `dc1467b` (2026-12-09), plus
the uncommitted `INSTALL.md` edits. It replaces `2026-11-20_project-documentation.md`.
The older docs are kept unchanged. §12 lists what changed since 2026-11-20 and what the
old doc now gets wrong.

**How to read the references.** Every path is relative to `desktop_app/`. Modules of
the app's own package are written without the `src/proteomics_assistant/` prefix, so
`core/paths.py:65` means `src/proteomics_assistant/core/paths.py`, line 65. The
vendored engine is written in full (`src/proteorift/...`). Line numbers are from
2026-12-09. They will drift, so treat them as pointers and search for the symbol
next to them.

**Marked as unverified** in this doc: the `embedding.weight` (30, 512) shape (§5.1),
the first launch on a clean Mac and on real macOS 14, the exact Gatekeeper wording for
a copy downloaded from Slack, a full SpeCollate search inside the new `.app` (§9.5),
and the look of the UI (§10).

---

## 1. Overview and the architectural rule

A macOS desktop chat app (PyQt6) for Apple Silicon. It runs two peptide-spectrum
search engines locally (SpeCollate, ProteoRift), runs Crux/Percolator for FDR, and lets
a local LLM (`qwen3:14b` through Ollama, `llm/ollama_client.py:19`) explain the results
and analyze the data afterwards. The user-facing name is **Proteomics Assistant
SaeedLab** (window title `ui/main.py:143`, header `:201`, greeting `:317`, Dock name
from the `.spec`, §9.3). The bundle file is still `ProteomicsAssistant.app` and the data
folders are still `ProteomicsAssistant`.

> **The LLM never does real work. It only classifies intent and explains numbers
> that deterministic code already computed.**

- `llm/router.py:31` `classify_search_intent` only picks one of three buckets:
  chat, specollate or proteorift.
- The searches are fixed code (`search/specollate_runner.py`,
  `search/proteorift_runner.py`). FDR comes from the real Crux binary
  (`search/percolator_runner.py:153`). The model only sees the JSON result
  (`ui/main.py:979` `_on_search_finished` builds the prompt from it).
- Code the model writes runs in a sandboxed subprocess (`sandbox/code_sandbox.py:526`
  `run_code`, §7). Only the real stdout and the files that run wrote count.
- Fragment ions for spectrum annotation are computed by the app's own code
  (`read_annotated_spectra`, `sandbox/psm_spectra.py:178`), never by the model. The
  prompt tells it to write no mass, residue or ion calculation of its own
  (`llm/ollama_client.py:600-603`).
- `sandbox/claim_guard.py:214` `find_violations` checks the model's final text
  against the real files (regex only, no LLM). See §6.4.
- Scan numbers for "pick N random spectra" are chosen by the app from the real file,
  not by the model (`ui/main.py:646` `_random_scan_note`).

New features must stay on this side of the line.

## 2. Layout and how to run

### 2.1 Folders

| Path | What it is |
|---|---|
| `run.py` | Dev launcher and PyInstaller entry. Puts `src/` on `sys.path` (`run.py:10`). |
| `src/proteomics_assistant/` | The app package, imported by absolute name. |
| `src/proteorift/` | ProteoRift 1.2.3, vendored, with the variable-mod and embedding changes (§4.3, §5). |
| `tests/` | Offline test suite (§10). `tests/README.md` is in Russian. |
| `scripts/prepare_bundle_assets.py` | Fills `resources/models` and `resources/sample_data` before a build. |
| `resources/` | Bundled weights and sample data (gitignored). |
| `docs/reports/`, `docs/prompts/` | Dated reports and the task prompts. |
| `mini_contexts_session/` | Session handoffs. |
| `data/`, `scratch/` | Gitignored test data and one-off scripts/measurements. |
| `ProteomicsAssistant.spec`, `pyproject.toml`, `requirements.txt`, `requirements-lock-macos-arm64.txt` | Packaging (§9). |
| `INSTALL.md` | Install guide for users (§9.6). |
| `.venv-build/` | Build venv on python.org 3.12.10 (gitignored, §9.1). |

### 2.2 Package modules (32 files, without `__init__.py`)

| Folder | Modules |
|---|---|
| top level | `app_launcher.py` (real entry point), `__main__.py` (`python3 -m proteomics_assistant`) |
| `core/` | `paths`, `bundled_assets`, `verified_download`, `run_history`, `uninstaller`, `engines`, `json_files`, `processes`, `real_paths` |
| `llm/` | `ollama_client`, `ollama_manager`, `router`, `workers` |
| `search/` | `search_common`, `specollate_runner`, `specollate_patch`, `proteorift_runner`, `percolator_runner`, `crux_manager`, `output_capture` |
| `sandbox/` | `code_sandbox`, `claim_guard`, `mgf_spectra`, `psm_spectra` |
| `ui/` | `main` (MainWindow), `widgets`, `theme`, `start_window`, `setup_window`, `restore_dialog` |

Small shared helpers: `core/engines.py:9-11` (`DISPLAY_NAMES`, `ENGINE_KEYS`,
`DEFAULT_ENGINE = "specollate"`), `core/json_files.py:9` `read_json`,
`core/processes.py:6` `terminate_then_kill`, `core/real_paths.py:6`
`abs_and_real_paths` (no Qt import, so `claim_guard` stays light).

### 2.3 Commands

```bash
# from desktop_app/
python3 run.py                                # start window -> setup window -> main window
python3 -m compileall -q src scripts run.py   # after every edit
python3 -m unittest discover -s tests -v      # offline tests, no Ollama needed
python3 scripts/prepare_bundle_assets.py      # before a build
.venv-build/bin/python -m unittest discover -s tests   # same tests on the build interpreter

# from desktop_app/src/
python3 -m proteomics_assistant               # same as run.py
python3 -m proteomics_assistant.ui.main       # main window only (ui/main.py:1086), needs Ollama on 11434
```

Importing `proteorift` creates `./output_dir` in the current directory
(`src/proteorift/run_search.py:28-29`). `output_dir/` is gitignored. Delete it if it
shows up.

## 3. Architecture and main flows

### 3.1 Startup (`app_launcher.py`)

1. **`--run-sandbox-script <path>`** (`app_launcher.py:22`). This runs before any
   Qt or Ollama import. It `exec`s the script and exits. The frozen app uses its own
   binary as the sandbox interpreter (§7.2), so this block must stay at the top.
2. Logging to `~/Library/Logs/ProteomicsAssistant/app.log`, a `sys.excepthook` and an
   `atexit` line.
3. When frozen, `os.chdir(paths.data_dir())` (`app_launcher.py:61-64`, comment `:58-60`).
   A Finder launch starts in `/`, which is read-only, and ProteoRift `mkdir`s
   `output_dir` on import.
4. `main()` (`app_launcher.py:101`): `QApplication`, theme, then the single-instance
   `QLockFile` (`_acquire_single_instance_lock`, `app_launcher.py:90`).
5. `paths.remove_stale_search_temp()` (`app_launcher.py:116`), then
   `aboutToQuit → ollama_manager.stop_server` (`app_launcher.py:119`).
6. **StartWindow** (`ui/start_window.py:21`): project folder plus two buttons.
   - Launch checks the folder with `paths.project_dir_problem` (through
     `ui/widgets.py:85` `reject_project_dir`), then opens SetupWindow
     (`on_launch`, `app_launcher.py:136`).
   - Delete the App runs `_UninstallWorker` (`app_launcher.py:78`) in a thread (§8.3).
7. **SetupWindow**, `SetupWorker.run` (`ui/setup_window.py:21`), in this order:
   1. `ensure_server_running` (`:24`): **fatal** on failure.
   2. Model check or pull, `qwen3:14b` (~9.3 GB) (`:28`): **fatal**.
   3. `crux_manager.ensure_crux` (`:39`): not fatal. FDR later reports itself unavailable.
   4. `proteorift_runner.ensure_proteorift_weights` (`:45`): not fatal.
   A fatal error shows the message and a **Retry** button (`ui/setup_window.py:85`).
8. **MainWindow** (`on_setup_complete`, `app_launcher.py:124`). Then
   `restore_dialog.offer_restore` (`ui/restore_dialog.py:69`) offers past runs
   (`run_history.list_recent_runs`, up to `MAX_RUNS = 40`, `core/run_history.py:17`).

No startup check for RAM, free disk, Rosetta or App Translocation exists (§11).

### 3.2 A chat message (`ui/main.py`)

1. `_on_send_clicked` (`:617`) starts the router in a `CallableWorker` with
   `pass_should_stop=True` (`:642`).
2. `_on_router_result` (`:675`):
   - an engine intent opens an `UploadCard` (`:705`, `_add_card` `:447`);
   - otherwise, with a results folder or a picked file, it starts a tool chat
     (`_analysis_turn` `:730`, `_start_tool_chat` `:809`);
   - otherwise, a plain streamed chat (`StreamChatWorker`, `:725`).

### 3.3 A search

1. `UploadCard` emits `run_requested(mgf, fasta, search_params)` (`ui/widgets.py:726`)
   or `sample_requested(search_params)` (`ui/widgets.py:733`).
2. `_on_run_requested` (`ui/main.py:894`) runs `estimate_runtime_bucket` in a worker,
   then `_start_search` (`:924`). The sample path is `_on_sample_requested` (`:939`).
3. `_launch_search` (`:954`) resets `search_common.current_run_dir` (`:961`) and runs
   `run_captured(…, before=unload_model)` (`:962`). The model is unloaded first to free
   unified memory (`llm/ollama_client.py:729`).
4. The runner (`run_specollate` / `run_proteorift`, picked through `_SEARCH_FUNCTIONS`,
   `ui/main.py:70`) stages the inputs, runs the engine with the MPS fallback, then
   Percolator, and returns the result dict (§4.1).
5. `_on_search_finished` (`ui/main.py:979`) writes one log line with engine, success,
   device, time, note and `search_params` (`:985`), clears the analysis target, shows
   the results card and streams the model's explanation of the JSON.

### 3.4 Analysis of a picked folder or file

- `_on_pick_analysis_file` (`ui/main.py:357`). A picked `.mgf` is indexed at once
  (`mgf_spectra.ensure_index`, `:381`). A file that cannot be indexed is not selected.
- The target is saved in `<data>/analysis_target.json` (`ANALYSIS_STATE_PATH`,
  `ui/main.py:109`).
- `_analysis_turn` (`ui/main.py:730`) builds the system prompt, the sandbox working
  folder (`_sandbox_dir_for`, `:818`) and, for an `.mgf`:
  - `ANALYSIS_ADDENDUM_MGF` instead of `ANALYSIS_ADDENDUM_BASE` (`:736`, §6.1);
  - the code prelude (`:763`) and the read paths (`:766`);
  - the PSM table if a matching run exists (`:767-776`), giving `PSM_ADDENDUM` with
    only the engine and run name, not the path (`:777-779`), because given the full
    path the model opened the run's files itself; otherwise `PSM_UNAVAILABLE_NOTE` (`:781`).

### 3.5 Stop and quit

- **Stop** (`_on_cancel_clicked`, `ui/main.py:534`) calls `thread.cancel()` on the
  router, chat and explain threads. That aborts the Ollama request and kills a
  running sandbox subprocess (§6.2, §7.2). The turn's history is rolled back (`:549`).
- **Quit during a search** (`closeEvent` `ui/main.py:570`, `_quit_during_search`
  `:602-615`). In this order: read `current_run_dir`, `kill_running_crux()` (`:608`),
  `discard_run_dir()`, `stop_server()`, release the lock, log, `os._exit(0)` (`:615`).
  `os._exit` is needed because PyTorch work cannot be cancelled, and Qt aborts on a
  normal exit with a running QThread.

## 4. Search engines

### 4.1 Shared contract (`search/search_common.py`)

Unchanged since 2026-11-20 (the file has no commits since then).
- `pick_device()` (`:65`): `mps`, then `cuda`, then `cpu`.
- `_stage_single_file()` (`:83`): each input gets its own `specollate_stage_*`
  folder in `<cache>/tmp` with **one symlink** to the real file.
- `_run_with_mps_fallback()` (`:117-164`) reruns on CPU and writes the reason into
  the result note:
  - before an MPS run, if `ollama_manager.models_in_gpu(wait_seconds=3)` reports any
    model in VRAM (`_GPU_FREE_WAIT_SECONDS`, `:34`);
  - on an MPS capacity error (`_MPS_CAPACITY_MARKERS`, `:22`);
  - on ProteoRift's "expected a non-empty list of tensors" (`_MPS_EMPTY_RESULT_MARKERS`, `:25`);
  - when Metal printed a GPU out-of-memory line during the run
    (`search/output_capture.py:24` `_MPS_OOM_MARKERS`).
- `empty_result()` (`:104`), `build_result()` (`:167`) → `_build_result()` (`:212`),
  `merge_params()` (`:184`), `finish_run()` (`:196`), `check_extensions()` (`:95`).
  A failed run that wrote no files is removed (`:251-255`, `_remove_empty_run_dir` `:259`).
- `current_run_dir` (`:38`) / `discard_run_dir()` (`:47`): used on quit (§3.5).

Live output is captured at the file-descriptor level by `search/output_capture.py:72`
`run_captured` and shown in `widgets.OutputLogCard` (`ui/widgets.py:860`).

### 4.2 SpeCollate (`search/specollate_runner.py`)

- Installed from pip (`specollate==1.1.1`).
- `DEFAULT_SEARCH_PARAMS`: 7 ppm, charge 5 (`:64`). The card shows tolerance
  (`TOLERANCE_RANGE`, `ui/widgets.py:515`) and max charge 1–5 (`ui/widgets.py:632-639`).
- `_reset_specollate_config()` (`:67`) runs before each search (SpeCollate caches its
  parsed `.ini` per process).
- `specollate_patch.apply()` (`search/specollate_patch.py:238`): lazy memmap of
  spectra and streamed embeddings.
- `estimate_runtime_bucket()` (`:41`) gives the "size" text before a search.

### 4.3 ProteoRift (`search/proteorift_runner.py`)

- **Vendored** in `src/proteorift/` (1.2.3). The module docstring (`:3`) still says
  "optional, separately installed": stale (§11).
- `DEFAULT_SEARCH_PARAMS`: 10 ppm, charge 3, `mods: []` (`:60`).
- The card shows tolerance and the mod checkboxes, no charge
  (`_UPLOAD_CARD_OPTIONS`, `ui/main.py:74-83`). ProteoRift's `charge` does not filter
  spectra. It only sets how many `charge-1..N` columns the `.pin` gets; the real
  filter is the fixed `[input] charge: 5` (`src/proteorift/search.py:116`, `:175`).
  Comment at `proteorift_runner.py:53-59`.
- `_make_searcher()` (`:76`) maps mod names to letters, dropping duplicates with
  `dict.fromkeys` (`:84`), sets `cache_dir = bundled_assets.hf_cache_dir()` and sets
  `searcher.model_paths` directly, so the bundled weights are used.
- `run_proteorift()` (`:92`), `run_proteorift_sample()` (`:126`). Both check
  `_mods_error()` (`:66`) **before** a run folder is created.
- `ensure_proteorift_weights()` (`:43`) is the setup step.
- **Vendored change vs upstream** (commit `0228d39`):
  `src/proteorift/src/atlespredict/dbsearch.py:85-103` `runSpeCollateModel` collects
  batch embeddings in `out_parts` and does one `torch.cat` at the end. Upstream
  re-concatenated on every batch, which copies all earlier embeddings each time
  (quadratic in the peptide count). An empty loader still returns an empty tensor
  (`:101-102`). `VendoredEmbeddingCollectionTests` (`tests/test_shared_helpers.py:461`)
  checks the output equals the old loop for peptides and spectra.

### 4.4 Percolator and Crux

Unchanged since 2026-11-20.

`search/percolator_runner.py`: `run_percolator()` (`:153`) runs `crux percolator` with
`Popen`; the handle is kept in `_running_process` (`:40`) so `kill_running_crux()`
(`:144`) can stop it on quit. PSM files are parsed by column name (`_read_psms`, `:60`),
mod brackets are stripped (`_MODIFICATION`, `:36`), and `fdr_table` uses
`FDR_LEVELS = (0.01, 0.05, 0.10)` (`:32`). Every failure returns
`{"available": False, "error": ...}` (`_failure`, `:43`).

`search/crux_manager.py`: Crux **4.3.2 x86_64** (`CRUX_VERSION`, `:23`), checked with
`ARCHIVE_SHA256` (`:29`), run under Rosetta. The arm64 build segfaults in Percolator.
This is deliberate, do not "fix" it. Lookup (`find_crux`, `:50`): `CRUX_BIN`, then the
app's own verified install, then `crux` on PATH. `_safe_extract()` (`:96`),
`ensure_crux()` (`:148`), `forget_confirmed()` (`:142`). The archive is downloaded on
the first run through `verified_download` (§8.4).

### 4.5 PIN `ScanNr` and `ExpMass`

- **SpeCollate:** `ScanNr` is the 0-based position of the spectrum among the `.mgf`
  blocks SpeCollate kept (≥ 10 peaks, `MIN_PEAKS`, `sandbox/psm_spectra.py:22`).
  `ExpMass` is the neutral precursor mass. `psm_spectra` checks every match by mass.
- **ProteoRift:** `ScanNr` is the spectrum index. The `ExpMass` column holds the
  **charge**, not a mass (`src/proteorift/src/atlespredict/postprocess.py:63`:
  `spec_mass = spec_charges[...]`). So `dM`/`absdM` are wrong too, and `psm_spectra`
  never matches a ProteoRift run. Upstream behaviour, deliberately left unfixed.
  Details and options: `docs/reports/2026-12-06_proteorift-pin-expmass-is-charge.md`.

## 5. Variable modifications (ProteoRift)

### 5.1 Vendored mechanics

- `config.AAMass` (`src/proteorift/src/atlesconfig/config.py:17`) always keeps every
  letter, including the mod letters `o`, `c`, `a`, `p`. `ModCHAR` (`config.py:69`) maps
  masses to letters. `config.Mods` (`config.py:81-85`) lists the three variable mods:
  `o` on M, `a` on `nt`, `p` on S/T/Y.
- The peptide vocabulary is `['_PAD'] + AAMass keys` (25 entries). The model is built
  with `vocab_size=30` (`src/proteorift/run_search.py:143`). Do not filter `AAMass` or
  `ModCHAR`, or the letter indices change. The weights' `embedding.weight` shape
  (30, 512) comes from a task prompt and is **not checked**.
- `ProteoRiftSearch(mods=...)` (`src/proteorift/search.py:39`) takes letters. Unknown
  letters raise `ValueError` (`:71`).
- The generated config sets `use_mods: {bool(self.mods)}` (`search.py:117`, `:176`),
  `num_mods: 1` (`:136`) and `pep_batch_size: 2048` (`:130`). With `num_mods: 1` each
  peptide carries at most one variable mod, even with several mods selected.
- `_selected_mods()` (`search.py:28`) narrows `config.Mods` to the chosen letters for
  one search and restores the full list (`_ALL_MODS`, `:24`) in `finally`. It wraps the
  search at `search.py:261` and `:326`.
- `load_peps()` (`src/proteorift/src/atlespredict/pepdataset.py:163`) reads
  `config.Mods` at call time (`:170`) and rewrites every `C` to `Cc` (fixed
  carbamidomethyl, `:196`). `add_mods()` (`:150`) and `apply_mod()` (`:129`) make the
  variants.

### 5.2 App side (commit `0228d39`)

- `UploadCard.MOD_CHOICES` (`ui/widgets.py:519`): Oxidation (M), Acetyl (N-term),
  Phospho (S/T/Y). One checkbox each (`:647`), **any combination, none checked by
  default**. Tooltip `MOD_TOOLTIP` (`:527`) gives the Unimod masses.
- `FIXED_MOD_LABEL` "Carbamidomethyl (C), fixed" (`:526`): shown checked and disabled
  (`:648`). It is not part of `search_params`, because ProteoRift always applies it.
- `_update_mod_notes()` (`:665`) shows `SEVERAL_MODS_WARNING` (`:536`) when more than
  one mod is checked, and `SAMPLE_MODS_NOTE` (`:537`, tooltip `SAMPLE_MODS_TOOLTIP`)
  for the built-in sample with mods: Percolator may fail to train on that small set.
- `search_params()` (`:671`) puts the checked keys into `mods` (`:681`).
- `proteorift_runner.MOD_LETTERS` (`:63`) maps `oxidation/acetyl/phospho` to
  `o/a/p`. `_mods_error()` (`:66`) refuses only a non-list or an unknown name.
- `ModChoiceTests` (`tests/test_reliability.py:1045`) checks the card keys match the
  runner's names.

### 5.3 Measured cost (drosophila)

Data: `data/160829_S_HPFG_01_04_dil1_10.mgf` + `data/drosophila-peptidome.fasta`,
10 ppm, charge 3, through `proteorift_runner.run_proteorift` (the app's path without
the UI). Single-mod rows are from 2026-11-16 (`scratch/summary_s3_*.json`, unchanged
from the 2026-11-20 doc). The all-three row is from 2026-12-05
(`scratch/summary_mm_dros_oap.json`, `scratch/log_mm_dros_oap.txt`).

| Mods | Target DB | Target PSMs | q ≤ 0.01 | q ≤ 0.05 | q ≤ 0.10 | Search time (s) | Max RSS (GB) |
|---|---|---|---|---|---|---|---|
| None | 341,937 | 6,002 | 0 | 533 | 696 | 293.7 | 7.76 |
| Oxidation (M) | 472,165 | 6,753 | 0 | 447 | 692 | 399.4 | 7.73 |
| Acetyl (N-term) | 671,912 | 7,135 | 0 | 488 | 698 | 534.6 | 6.34 |
| Phospho (S/T/Y) | 1,285,923 | 7,002 | 0 | 449 | 705 | 1220.2 | 8.32 |
| Oxidation + Acetyl + Phospho | 1,746,126 | 7,320 | 0 | 405 | 680 | 1594.0 | 10.25 |

- RSS is in 10⁹ bytes (`maximum resident set size` 10,245,324,800 for the last row).
  The all-three run stayed on MPS (`final_device: mps`), no CPU fallback.
- 1594.0 / 293.7 ≈ 5.4×: the "5.4× the no-mod time" in the runner comment.
- All three: 2 modified PSMs at q ≤ 0.05; in `target.pin`, 20,362 of 72,147 rows carry
  a variable mod.
- q ≤ 0.01 is empty in every run, with or without mods.
- Smaller checks of all three mods: `drosophila_chunk_01.fasta` (196,228 peptides,
  295.8 s, 7.98 GB RSS, q ≤ 0.05: 46); the built-in sample ran, but Percolator failed
  with "cannot find an initial direction with positive training examples". That is why
  the card shows `SAMPLE_MODS_NOTE`.

The 2026-11-20 doc said several mods at once ran out of GPU memory (user-reported).
The 2026-12-05 run above did not, on this 24 GB M4 Pro. On a 16 GB Mac it was not
tried.

### 5.4 Acetyl limitation

`apply_mod()` skips `nt` when `pep[1].islower()` (`pepdataset.py:136`). Every `C` is
already `Cc` (`:196`), so peptides that start with C never get N-terminal acetyl (about
3% of drosophila peptides). Accepted and left unchanged on purpose.

## 6. LLM layer (`llm/`)

### 6.1 Model settings and prompts (`llm/ollama_client.py`)

- `MODEL_NAME = "qwen3:14b"` (`:19`). Host from `_host`, default 11434 (`:23`),
  switched by `set_host()` (`:27`).
- `NUM_CTX = 16384` (`:221`). `THINK = False` (`:227`), passed on every call (`:200`).
- Prompts: `TOOLS_GLOSSARY` (`:230`), `CHAT_SYSTEM_PROMPT` (`:251`),
  `ROUTER_SYSTEM_PROMPT` (`:263`), `_RELIABILITY_NOTE` (`:300`),
  `RESULT_EXPLAIN_SYSTEM_PROMPTS` (`:309`), `ANALYSIS_ADDENDUM_BASE` (`:325`),
  `ANALYSIS_ADDENDUM_MGF` (`:487`), `MGF_ADDENDUM` (`:518`), `PSM_ADDENDUM` (`:576`),
  `PSM_UNAVAILABLE_NOTE` (`:655`) and the tool schema `PANDAS_TOOL` (`:661`). The user
  words these on purpose. Edit them carefully.
- **MGF turns get a shorter base prompt** (commit `b5dcc9a`): `_mgf_analysis_addendum()`
  (`:478`) removes the `_RESULT_FILE_ONLY_PARTS` (`:430`) from the base text (`.pin`,
  `percolator/`, `fdr_summary.json`, column discovery, the Percolator plot example).
  Reason (comment `:425-429`): in 15 of 24 live runs qwen3:14b followed that text
  instead of calling `read_annotated_spectra`. Each part must be found, so a later edit
  of the base text fails loudly at import.
- `PSM_ADDENDUM` tells the model to use `spec["theoretical"]` and `spec["matches"]`
  and write no ion math (`:600-603`), how to pass the tolerance (`:606-610`: Da or no
  unit → `tolerance=`, ppm → `tolerance_ppm=`, none → default 0.02 Da, quote the printed
  tolerance), to draw a single color for "matched peaks in one color", and to answer
  without a plot when only the peptide or q-value is asked.

### 6.2 Calls, timeouts and Stop

- Calls: `stream_chat()` (`:684`), `chat_once()` (`:720`), `chat_with_tools()` (`:739`).
  All stream internally through `_chat_chunks()` (`:183`) and `_collect_stream()`
  (`:694`), so they can be stopped. `_chat_options()` (`:712`) sets `num_ctx` and an
  optional `num_predict`; only the router passes one (§6.3).
- `_chat_chunks` uses its own httpx client with `trust_env=False` (`:191`).
- Timeouts (`:42-45`): connect 5 s, write 60 s, first chunk 600 s, gap between chunks
  300 s. **Estimated, not measured** (comment `:30-41`). A hit raises `ModelTimeout` (`:52`).
- `CancelToken` (`:56`): `cancel()` shuts down the socket of every request under the
  token; the worker raises `RequestCancelled` (`:48`).
- `unload_model()` (`:729`) frees the model's memory before a search (best effort).

### 6.3 Router and workers

- `llm/router.py`: `HISTORY_WINDOW = 6` (`:12`) messages plus the new one, reply capped
  at `ROUTER_NUM_PREDICT = 8` tokens (`:15`). `_parse_intent` (`:20`) falls back to chat.
- `llm/workers.py`:
  - `CancellableMixin` (`:19`), `CallableWorker` (`:39`, `pass_should_stop` `:45-53`),
    `StreamChatWorker` (`:66`).
  - `ToolChatWorker` (`:97`): up to `MAX_TOOL_ROUNDS = 3` (`:119`) rounds of
    `chat_with_tools` → `run_code`, with `code_prelude` and `read_paths`.
  - **Unfinished-promise nudge** (commit `b5dcc9a`): if the model ends a turn with
    "Let me try …" / "I'll …" and no tool call (`_PROMISE`, `:131`; not an offer to the
    user, `_USER_OFFER` `:136`; `_is_unfinished_promise` `:260`), the worker adds one
    extra round with `_PROMISE_NUDGE` (`:137`). Once per turn, so it cannot loop
    (`:192-200`).
  - For a raw `.mgf`, `require_explicit_selection` blocks any tool call until a user
    message names a scan number or TITLE (`:204`, `_has_explicit_selection` `:270`,
    `_SCAN_OR_TITLE_REFERENCE` `:125`). `ATTACHMENT_NOTE_PREFIX` (`:16`) keeps digits in
    an attached path from counting.

### 6.4 Claim guard

`_finalize()` (`llm/workers.py:282`) runs `claim_guard.find_violations()`
(`sandbox/claim_guard.py:214`) on the final text. It flags a `.csv/.png/.jpg` name that
is not a known file (`KnownFiles`, `:75`), or a known file described as created this
turn when it was not. On a violation, `_request_correction()` (`:296`) asks once with
tools off. If that fails too, the reply is replaced by a fixed statement of the real
files. The wording checks are bounded English heuristics (`claim_guard.py:1-17`). In
live use this replacement sometimes hides an otherwise correct answer (§11).

### 6.5 MGF and PSM helpers for the sandbox (`sandbox/`)

`mgf_spectra.py` (unchanged): `scan_number()` (`:27`), index at
`<cache>/mgf_index/<sha1[:16]>.json` (`index_path_for` `:41`, `_build_index` `:53`,
`_load_index` `:94`), `ensure_index` (`:116`), `scan_numbers` (`:120`), `blocks`
(`:125`). `sandbox_prelude()` (`:181`) defines `read_spectra(scans)`, stdlib only.

`psm_spectra.py` (commits `6dc34ec`, `b5dcc9a`):
- Module side: `MASS_TOLERANCE_DA = 0.02` (`:24`, precursor mass check of PIN rows),
  `RUN_CHECK_ROWS = 200`, `RUN_MATCH_FRACTION = 0.95` (`:25-26`).
  `find_matching_run()` (`:67`), `_build_table()` (`:77`), `ensure_psm_file()` (`:101`,
  cached in `<cache>/psm_index/`).
- Sandbox prelude source `_READ_ANNOTATED_SOURCE` (`:126`), added by
  `sandbox_prelude()` (`:246`):
  - fragment tolerance default `_FRAGMENT_TOLERANCE_DA = 0.02` (`:133`); limits
    0.001–1.0 Da and up to 200 ppm (`:135-137`), checked by `_tolerance_window()`
    (`:162`); giving both Da and ppm is an error;
  - `read_annotated_spectra(scans, tolerance=None, tolerance_ppm=None)` (`:178`):
    the spectrum plus `peptide`, `q_value`, `proteins`, `tolerance` (label),
    `theoretical` (every b/y ion, 1+ and also 2+ for precursor charge ≥ 3) and
    `matches` (the **nearest** peak within the tolerance for each ion, with
    `theoretical_mz` and `error`). It prints the tolerance used, the scans without a
    peptide, and a warning for scans with q > `_UNRELIABLE_Q = 0.01` (`:138`);
  - `list_identified_scans(max_q=0.01, limit=20)` (`:225`): best scans first, at most
    `_MAX_LISTED_SCANS = 20` (`:139`), and the lowest q-value when none pass.
- Works only with SpeCollate runs (§4.5).

### 6.6 Ollama server (`llm/ollama_manager.py`)

Unchanged since 2026-11-20.
- `ensure_server_running()` (`:237`): the user's server on `USER_HOST` (`:35`) if it is
  ≥ `MIN_OLLAMA_VERSION` 0.9.0 (`:41`); else the user's binary if new enough; else the
  **private Ollama** `PRIVATE_OLLAMA_VERSION = "0.34.4"` (`:43`), SHA-checked
  (`:46`), on `PRIVATE_PORT = 11435` (`:36`) with its own `OLLAMA_*`, `OLLAMA_MODELS`
  and `HOME` (`_private_env` `:222`). It is downloaded on the user's Mac, never bundled.
- Startup wait up to 30 s (`:48`). `models_in_gpu()` (`:271`), `stop_server()` (`:289`),
  `kill_leftover_private_server()` (`:299`), `pull_model_with_progress()` (`:325`),
  `remove_model_from_user_ollama()` (`:339`), `describe_failure()` (`:396`).

## 7. Code sandbox and its threat model (`sandbox/code_sandbox.py`)

### 7.1 Checks before running

`run_code(code, run_dir, timeout=30, read_paths=None, should_stop=None, prelude="")`
(`:526`). In order:
1. `code` must be a string (`:547`).
2. `run_dir` must exist and be inside the workspace.
3. `/usr/bin/sandbox-exec` (`SANDBOX_EXEC`, `:344`) must exist (`:555-556`). If not,
   the code is **not run** (fail closed).
4. Markdown fences are stripped (`:558`).
5. `_check_imports()` (`:288`), using `ast.walk`:
   - imports must be in `ALLOWED_IMPORTS` (`:44`): pandas, numpy, json, math,
     statistics, re, collections, itertools, ast, datetime, functools, heapq, bisect,
     decimal, fractions, textwrap, string, random, matplotlib;
   - bare-name calls to `__import__`, `eval`, `exec`, `compile` are rejected
     (`_DANGEROUS_CALLS`, `:58`);
   - a syntax error is retried once through `_parse_with_autofix()` (`:199`):
     `_autofix_bare_escapes()` (`:88`) and `_autofix_fstring_backslash()` (`:137`);
   - `_recolor_invisible()` (`:233`) rewrites white or black plot colors to
     `tab:orange` / `tab:purple` (`:214-215`). Text calls are left alone (`:213`).
     Any other color the user asks for is kept.

### 7.2 Running

- `_RUNNER_TEMPLATE` (`:325`) sets rlimits in the child, then the `{prelude}`, then the
  model's code inside `try`.
- Command: `SANDBOX_EXEC -p <profile>` (`:591`) plus `sys.executable -I <script>` in
  dev, or `sys.executable --run-sandbox-script <script>` when frozen (`:586-588`, §3.1).
- `_run_subprocess()` (`:505`) polls every 0.1 s and kills the process on timeout
  (`DEFAULT_TIMEOUT_SECONDS = 30`, `:62`) or when `should_stop()` is true.
- A cancelled run returns a failure without its output (`:604`).
- After the run: `files_written` from an mtime diff (`:607`); more than
  `MAX_IMAGES_PER_CALL = 20` (`:64`) images fails the call (`:624`); stdout capped at
  `_STDOUT_LIMIT = 8000` characters (`:63`); empty stdout on success gets a warning
  note (`:647`).

### 7.3 Profile, environment, working folder

- `_sandbox_profile()` (`:416-445`):
  ```
  (version 1)
  (allow default)
  (deny network*)
  (deny process-fork)
  (deny process-exec*)
  (allow process-exec (literal <sys.executable>) [<Python.app interpreter>, dev only])
  (deny mach-lookup)
  (deny appleevent-send)
  (deny file-read* (subpath "/Users") (subpath "/Volumes") (subpath "/private/var/folders") (subpath "/private/tmp"))
  (allow file-read-metadata)
  (allow file-read* <runtime paths> <work dir> <scratch> <read_paths>)
  (deny file-write*)
  (allow file-write* <work dir> <scratch> (literal "/dev/null"))
  [(deny file-write* <run dir entry> <fdr_summary.json> <target.pin> <decoy.pin> (subpath <percolator/>)), run dirs only]
  ```
  - **Python.app exec** (`:420-423`, commit `dc1467b`): python.org's `bin/python3.12`
    is a stub that re-execs `Resources/Python.app/Contents/MacOS/Python`. That second
    exec is allowed in dev only, never in the frozen app.
  - **Protected results** (commit `d9c37a1`): when the work dir is a run dir
    (`_is_run_dir`, `:382`: `workspace/<engine>/runs/<timestamp>`),
    `_protected_write_rules()` (`:404`) denies writes to the run dir entry itself,
    `_PROTECTED_RUN_FILES` and `_PROTECTED_RUN_FOLDERS` (`:400-401`). New files in the
    run dir are still allowed. The rule comes last because the last matching rule wins
    (`:425`). The prompt tells the model these files are read-only
    (`llm/ollama_client.py:385`, `:451`). Covered by `SandboxResultProtectionTests`
    (`tests/test_reliability.py:1595`), which uses `random._os` to get past the import
    check so the OS sandbox itself is tested.
  - Runtime paths: `_runtime_read_paths()` (`:362`), plus `_MEIPASS` and the `.app`
    when frozen (`:369`).
- `_sandbox_env()` (`:448`): nothing is inherited. `PATH=/usr/bin:/bin`; `HOME`,
  `TMPDIR`, `MPLCONFIGDIR` under `<cache>/sandbox`; `LANG`/`LC_ALL=en_US.UTF-8`;
  `MPLBACKEND=Agg` (without it `plt.show()` hangs forever); `PYTHONNOUSERSITE=1`;
  `PYTHONDONTWRITEBYTECODE=1`.
- `working_dir_for()` (`:473`): a folder inside the workspace is used as is, except
  the ones `_needs_mirror()` (`:388`) lists: the workspace root, the folders above the
  runs (`workspace/<engine>`, `workspace/<engine>/runs`) and a run's `percolator/`.
  Those, and every folder outside the workspace, get a mirror
  `<workspace>/analyses/<name[:60]>-<sha1[:10]>` of symlinks, and the source becomes a
  read path.

### 7.4 Threat model

The sandbox is for a model that makes mistakes but cooperates. It is **not** a
boundary against an attacker.
- The AST check is a guard rail. It can be bypassed (e.g. through attribute access, as
  the protection test does on purpose).
- The Seatbelt profile blocks network, new processes, reads of user and temp folders,
  and writes outside the work and scratch folders. It starts from `(allow default)`,
  so `/etc`, `/System`, `/usr`, `/Library` stay readable.
- Apple has deprecated `sandbox-exec`. It still works on macOS 15.5 (this machine). If
  it goes away, the app stops running generated code; it does not run it unsandboxed.
  A Docker-based alternative is being planned separately
  (`docs/reports/2026-12-09_docker-sandbox-macos-plan.md`, not part of this doc).

## 8. Storage (`core/paths.py`)

### 8.1 Folders

Unchanged since 2026-11-20. `APP_NAME = "ProteomicsAssistant"` (`:25`); the rename to
"Proteomics Assistant SaeedLab" did **not** change any folder name.

| What | Where | Ref |
|---|---|---|
| data | `~/Library/Application Support/ProteomicsAssistant` | `data_dir`, `:47` |
| cache | `~/Library/Caches/ProteomicsAssistant` | `cache_dir`, `:51` |
| logs | `~/Library/Logs/ProteomicsAssistant` (`app.log`, `ollama_serve.log`) | `logs_dir`, `:55` |
| workspace | `<data>/workspace` | `workspace_dir`, `:61` |
| search runs | `<workspace>/{specollate,proteorift}/runs/<%Y-%m-%d_%H-%M-%S>/` | `new_run_dir`, `:78`; format `:35` |
| spectrum images | `<workspace>/spectra_graphs/<timestamp>/` | `new_spectra_dir`, `:82` |
| sandbox mirrors | `<workspace>/analyses/` | `analysis_mirrors_dir`, `:87` |
| Crux | `<data>/crux/` | `crux_dir`, `:92` |
| private Ollama | `<data>/ollama/` | `ollama_dir`, `:96` |
| settings | `<data>/settings.ini` | `settings`, `:164` |
| lock | `<data>/app.lock` | `lock_file_path`, `:121` |
| analysis target | `<data>/analysis_target.json` | `ui/main.py:109` |
| temp | `<cache>/tmp` | `temp_dir`, `:100` |
| sandbox scratch | `<cache>/sandbox` | `sandbox_scratch_dir`, `:117` |
| MGF index | `<cache>/mgf_index/` | `sandbox/mgf_spectra.py:41` |
| PSM tables | `<cache>/psm_index/` | `sandbox/psm_spectra.py:101` |
| HF fallback downloads | `<cache>/huggingface` | `core/bundled_assets.py:65` |
| bundled resources | `desktop_app/resources` in dev, `_MEIPASS` when frozen | `resources_dir`, `:133` |

Nothing is written to `~/Downloads`. `legacy_paths()` (`:149`) lists where old versions
wrote; only the uninstaller uses it.

### 8.2 Project folder

- Default `~/Documents/ProteomicsAssistant`. Results get there only through
  "Save to project folder" (`ui/widgets.py:754` `SaveToProjectRow` →
  `paths.export_to_project`, `:219`).
- `project_dir_problem()` (`:179`) rejects the app's own data, cache or logs folders
  and anything inside them. Checked in the StartWindow and in
  `ui/main.py:834` `_on_change_project_folder`.
- `is_inside_workspace()` (`:65`) resolves symlinks before comparing.

### 8.3 Cleanup and uninstall

- `remove_stale_search_temp()` (`:104`) deletes `specollate_stage_*` and
  `specollate_patch_*` in `<cache>/tmp` at startup.
- Left behind after quitting mid-search: the engines' own `*_prep_*` folders and
  `tmp*.ini` in the system `$TMPDIR`. The app does not manage them.
- `core/uninstaller.py`: `planned_removals()` (`:21`) lists data, cache, logs and the
  legacy paths (`:24`), never the project folder. `uninstall()` (`:30`) stops the
  servers (`:38-39`), removes `qwen3:14b` from the user's Ollama only if the app pulled
  it (`:35`, `:41-43`), and moves the `.app` to the Trash when frozen (`:58-61`).
  `INSTALL.md` tells users exactly this.

### 8.4 Bundled assets and downloads

- `core/bundled_assets.py`: `ASSETS` (`:16`) lists the HuggingFace files with pinned
  revisions and SHA-256: ProteoRift weights, SpeCollate weights, the sample FASTA and
  two sample MGFs. Getters: `proteorift_weights()` (`:79`), `sample_data()` (`:90`),
  `describe()` (`:101`). These are **inside the `.app`** (`Contents/Resources/models`,
  1.2 GB; `sample_data`, 44 MB).
- `core/verified_download.py` (Crux and the private Ollama):
  - **certifi** (commit `dc1467b`): `import certifi` (`:15`),
    `_SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())` (`:20`),
    passed to `urlopen` (`:44`). The frozen app and python.org Python have no usable
    system CA path, so HTTPS failed with `CERTIFICATE_VERIFY_FAILED` (comment `:18-19`)
    and the app could not download Crux or Ollama on a clean Mac.
  - `download()` (`:39`) hashes while writing and deletes the file on a mismatch;
    `download_checked()` (`:58`); `is_verified()` (`:73`), `mark_verified()` (`:80`).
- The model (`qwen3:14b`, ~9.3 GB) is pulled through Ollama, not through this module.

## 9. Build and distribution

The `.app` must only be built when the user asks for it.

### 9.1 Build interpreter and lock file

- **python.org Python 3.12.10** at
  `/Library/Frameworks/Python.framework/Versions/3.12`, in a venv `.venv-build`
  (gitignored, `.gitignore`). 3.11 was dropped: code the model writes nests the same
  quote type in f-strings, which needs 3.12. The old pyenv build linked a libpython
  that needed macOS 15.1.
- `requirements-lock-macos-arm64.txt` pins all **56** packages, transitive ones
  included (e.g. `torch==2.8.0`, `numpy==2.2.6`, `PyQt6==6.11.0`,
  `pyinstaller==6.22.3`). **certifi** is the one exception: it is the CA list, keep it
  recent (now `2026.11.20`). Header lines 1-6 give the commands:
  ```bash
  /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 -m venv .venv-build
  .venv-build/bin/pip install --no-deps --only-binary=:all: -r requirements-lock-macos-arm64.txt
  ```
  `--no-deps` keeps pip from pulling newer transitive versions; `--only-binary` makes
  a missing wheel fail instead of compiling.
- `requirements.txt` keeps the direct, exact pins for development and now lists
  `certifi` plus a pointer to the lock file. `pyproject.toml` lists `certifi` too.

### 9.2 `.spec` (`ProteomicsAssistant.spec`)

- Entry `run.py`, `pathex=['src']` (`:35-37`). Every `proteomics_assistant.*` module
  is a hiddenimport, globbed from `src/` (`:14-21`).
- `collect_all` for specollate (`:22`), huggingface_hub (`:25`), ollama (`:27`),
  proteorift (`:29`) and matplotlib (`:31`). **torch is no longer `collect_all`ed**
  (`:24`): PyInstaller's own hook collects it, and `collect_all` also added
  `torch/include` (C++ headers).
- `hooksconfig={'matplotlib': {'backends': ['QtAgg', 'Agg']}}` (`:42`).
- `excludes` (`:46`): PyQt5, PySide2, PySide6, nltk, IPython, wandb, tkinter.
- `target_arch='arm64'` (`:65`): torch has no x86_64 macOS wheels; Intel Macs are not
  supported.
- Data: `resources/models → models`, `resources/sample_data → sample_data` (`:9-12`).
- Onedir: `COLLECT` (`:69`) + `BUNDLE` (`:78`). Bundle id
  `edu.fiu.pcdslab.proteomicsassistant` (`:82`), version 1.0.0.
- No Ollama binary and no model are bundled.

### 9.3 Name and Info.plist

- `CFBundleName` and `CFBundleDisplayName` = "Proteomics Assistant SaeedLab"
  (`:84-85`): Dock and menu bar. In Finder the bundle is still
  `ProteomicsAssistant.app`, and the data folders keep `ProteomicsAssistant` (§8.1), so
  existing user data stays where it is.
- `LSMinimumSystemVersion '14.0'` (`:88`): the highest `minos` in the bundle is 14.0
  (numpy extension modules, `torch/lib/libomp.dylib`; checked with `vtool
  -show-build`). The main executable itself is `minos 11.0`. The downloaded private
  Ollama also needs 14.

### 9.4 Packaging of the vendored ProteoRift (resolved)

The 2026-11-20 doc listed as an unverified risk that PyInstaller might collect the
site-packages `proteorift` instead of the vendored one. Checked on the 2026-12-09
build:
- `PYZ-00.toc` lists 21 `proteorift.*` modules, from `src/proteorift`.
- The frozen app's `--run-sandbox-script` reported `selected_mods True` (the vendored
  `_selected_mods`) and `out_parts True` (the vendored `dbsearch.runSpeCollateModel`).
- The build log warnings "skipping data collection / library collection for module
  'proteorift' as it is not a package" are harmless: the vendored package has no data
  files or dylibs to collect, and the modules themselves are in the PYZ.

### 9.5 Results of the 2026-12-09 build

| Check | Result |
|---|---|
| `.app` size | 1.7 GB (`du -sh`); of that `Resources/models` 1.2 GB |
| Architectures | `arm64` only (`lipo -archs`) |
| Info.plist | Name/DisplayName "Proteomics Assistant SaeedLab", `LSMinimumSystemVersion` 14.0 |
| Signature | ad-hoc (`Signature=adhoc`, no TeamIdentifier), `codesign` verify OK |
| Zip | `dist/ProteomicsAssistant.zip`, 945,253,307 bytes (≈ 0.88 GiB), made with `ditto -c -k --sequesterRsrc --keepParent` |
| Vendored ProteoRift | inside, see §9.4 |
| Tests on `.venv-build` | 121 OK (§10) |
| Build log | only scipy SDK warnings and the harmless proteorift warnings |

Not checked: a first run on a clean Mac (no Ollama, no Crux, no Rosetta), a real
launch on macOS 14 (this machine runs macOS 15.5), the exact Gatekeeper wording for the
copy downloaded from Slack, and a SpeCollate search inside this `.app`.

`dist/ProteomicsAssistant/` (the onedir intermediate) is not needed for distribution
and can be deleted.

### 9.6 Distribution and `INSTALL.md`

- The user sends the zip through Slack himself. No GitHub release and no lab website.
- Requirements stated in `INSTALL.md`: Apple Silicon, macOS 14+, 16 GB RAM minimum
  (24 GB recommended), about 12 GB free disk to install, 20 GB recommended, internet on
  first launch, Rosetta 2 for the FDR step.
  - The 12 GB is the sum: model 9.3 GB + app 1.7 GB + zip 0.88 GB + Ollama. The 20 GB is
    a safety margin for search results, **not** a measurement.
  - Rosetta can be installed after the first launch; Crux is downloaded the first time
    an FDR step runs.
- Install: move the app to Applications **before** opening it (otherwise App
  Translocation runs it from a read-only copy). No Developer ID, so the first launch is
  blocked: Open Anyway in Privacy & Security (macOS 15+), right-click → Open (macOS 14),
  or `xattr -dr com.apple.quarantine /Applications/ProteomicsAssistant.app` for the
  "is damaged" message.
- Also: Finder vs Dock name, the TCC prompts coming back after every new build, the
  proxy/HTTPS-inspection warning, what Delete the App removes, and "If something goes
  wrong" (Retry button, send `~/Library/Logs/ProteomicsAssistant/app.log`).
- The latest `INSTALL.md` edits (disk wording, Rosetta later, Finder/Dock name, the
  Delete-the-App list, the troubleshooting section) are **not committed yet**.

## 10. Testing

Run from `desktop_app/`: `python3 -m unittest discover -s tests -v`. No Ollama, no
search engine and no user storage are needed. Last run (2026-12-09, on
`.venv-build`, Python 3.12.10): **121 tests, OK, 15.7 s** (84 in
`test_reliability.py`, 37 in `test_shared_helpers.py`).

How isolation works (`tests/README.md`, in Russian):
- `paths._location` is replaced before `ui.main` is imported, so data, cache, logs and
  Documents point to a temp folder (`tests/test_reliability.py:43-50`).
- `QT_QPA_PLATFORM=offscreen` (`:29`). The Ollama host points to a closed local port.
- `test_reliability.py` replaces both runner modules with stubs before import
  (`:59-79`), so no GPU library loads.

`tests/test_reliability.py`:

| Class | Line | Covers |
|---|---|---|
| `DecodeTests` | 186 | unreadable, missing or BOM `.mgf` picks |
| `MgfSpectraTests` | 241 | MGF index, scan numbers |
| `RecolorTests` | 314 | `_recolor_invisible` |
| `PsmSpectraTests` | 346 | MGF prompt has no result-file text (`:347`), PSM matching by mass, tolerance and nearest peak (`:426`), `list_identified_scans` and the unreliable-q warning (`:465`), `read_annotated_spectra` in the real sandbox (`:492`) |
| `PreviewTests` | 508 | CSV/image previews in analysis cards |
| `GuardTests` | 592 | claim guard |
| `ToolTests` | 623 | `ToolChatWorker` rounds, correction, cancel, promise nudge |
| `OperationTests` | 769 | UI state machine (cards, routing, restore) |
| `ModChoiceTests` | 1045 | mod checkboxes, fixed C, warnings, card keys = runner names |
| `FakeOllama` | 1120 | local HTTP server that hangs, is slow, drops, or returns a tool call |
| `ClientTests` | 1258 | `CancelToken` (`:1267`), timeouts |
| `LiveStopTests` | 1324 | Stop to idle UI within `STOP_LIMIT_S = 2.0` (`:1328`) |
| `QuitTests` | 1555 | closing while a worker is finishing |
| `SandboxCancelTests` | 1570 | Stop kills running sandbox code |
| `SandboxResultProtectionTests` | 1595 | **new:** run-dir results write-protected, mirrors for folders above runs and `percolator/` |
| `StrictGuardTests` | 1663 | stricter claim guard cases |
| `GuardWorkerTests` | 1753 | guard inside `ToolChatWorker` |
| `IsolationTests` | 1792 | tests do not touch real storage |
| `ScientificTests` | 1800 | FDR summaries equal the original, composed prompts |

`tests/test_shared_helpers.py`: `VerifiedDownloadTests` (50), `TerminateThenKillTests`
(90), `PathsTests` (107), `JsonAndHistoryTests` (148), `RealPathTests` (183),
`LlmHelperTests` (215), `RunnerHelperTests` (254), `SpeCollateRunnerTests` (280),
`ProteoRiftRunnerTests` (336), `VendoredProteoRiftSearchTests` (405) and, **new**,
`VendoredEmbeddingCollectionTests` (461). The last three import the real vendored
package through `_import_proteorift()` (`:326`) and skip if torch/proteorift cannot be
imported.

What the tests do **not** cover: a real search, a real Ollama model, a real Crux run,
the look of the UI, the frozen `.app` (checked by hand, §9.4-9.5) and a first launch on
a clean Mac.

## 11. Known issues

Platform and distribution:
- **Rosetta and Crux.** Crux is x86_64 under Rosetta on purpose (§4.4). Apple has said
  macOS 27 is the last release with general-purpose Rosetta; on macOS 28 (expected
  autumn 2027) the FDR step will stop working unless an arm64 Percolator that does not
  segfault is found. Rosetta is also not installed by default; without it the FDR step
  is unavailable (`INSTALL.md` explains how to install it).
- **`sandbox-exec` is deprecated** (§7.4). No removal date. Newer versions may print a
  deprecation warning on stderr.
- **Ad-hoc signing.** No Developer ID: every user goes through Open Anyway / right-click
  Open / `xattr` once (§9.6), and the TCC prompts (Desktop, Documents, Downloads) come
  back after every new build, because an ad-hoc signature changes with each build.
  A Developer ID plus notarization would remove both.
- **No startup checks** for RAM, free disk, Rosetta or App Translocation. A user with
  8 GB RAM, a full disk or a translocated app gets a failure later instead of a clear
  message at start.
- Proxies or HTTPS inspection on university networks can break the first-launch
  downloads even with certifi (documented in `INSTALL.md`).

ProteoRift and mods:
- ProteoRift writes the **charge** into the PIN `ExpMass` column, so `dM`/`absdM` are
  wrong and spectrum annotation never finds ProteoRift results (§4.5). Upstream code,
  deliberately unfixed; the effect on FDR was not measured.
- Acetyl is not applied to peptides that start with C (§5.4, about 3%).
- `config.Mods` is process-global; `_selected_mods` assumes one search at a time, and
  the app runs only one.
- DB size, time and memory grow with each mod; all three need ~10 GB RSS on drosophila
  (§5.3). Not tried on a 16 GB Mac. q ≤ 0.01 is empty on drosophila in every run.
- The weights accept at most 30 vocabulary letters (`run_search.py:143`); now 25.
- When another model holds VRAM, the search runs on CPU, which is much slower (§4.1).

LLM behaviour (seen in live runs with qwen3:14b):
- The claim guard sometimes replaces an otherwise correct answer with its fixed
  statement of the real files (§6.4).
- The model sometimes calls a q-value such as 0.024 reliable or "below 0.01", even
  though `read_annotated_spectra` prints the unreliable warning.
- No `num_predict` cap on chat and tool turns (only the router has one): one live run
  looped "Let me try a different approach…" for 677 s
  (`docs/prompts/2026-12-06_qwen14b-lora-feasibility.md:107`).
- Ion labels on annotated spectrum plots can overlap when many peaks are close together.
- Chat history is not trimmed to `NUM_CTX`; it is only cut back after a cancelled turn
  (`ui/main.py:549`, `:1059`).

Stale text in the code:
- `search/proteorift_runner.py:3` says ProteoRift is "an optional, separately installed
  package".
- `src/proteorift/__init__.py:5` has `__version__ = "1.0.0"`; the vendored code is 1.2.3.

Runtime:
- Whether a real Ollama stops prompt processing when the client goes away on Stop was
  not measured.
- Engine temp files stay in the system `$TMPDIR` after quitting mid-search (§8.3).
- Old runs under `~/Downloads/...` are not migrated; only the uninstaller deletes them.

Deferred (ask first): a persistent sandbox worker instead of one subprocess per call.

## 12. Change log since 2026-11-20

Commits in `desktop_app/.git`, oldest first. HEAD is `dc1467b` on `fresh-main`, not
pushed.

| Date | Commit | What changed |
|---|---|---|
| 2026-11-20 | 2e264cc | Docs: ProteoRift vendoring and mods prompts, handoff. |
| 2026-12-06 | 0228d39 | ProteoRift: any combination of mods per run, fixed C shown, several-mods and sample warnings, a log line per search, one `torch.cat` for embeddings (§4.3, §5.2). ExpMass=charge documented. |
| 2026-12-06 | d9c37a1 | Sandbox: search result files in run folders write-protected, mirrors for the folders above runs and `percolator/`; the LLM is told they are read-only (§7.3). |
| 2026-12-06 | 26dd6f2 | The 2026-11-20 doc committed. |
| 2026-12-06 | 6dc34ec | Spectrum annotation: user-set fragment tolerance (default 0.02 Da), nearest-peak match, `list_identified_scans`, unreliable-q warning, user colors (§6.5). |
| 2026-12-07 | b5dcc9a | `theoretical` b/y ions returned; prompt maps the user's steps to them; MGF prompt without the result-file text; tolerance in ppm; one extra round on an unfinished promise (§6.1, §6.3). |
| 2026-12-09 | dc1467b | Build on python.org 3.12.10 for macOS 14+ arm64: certifi for downloads, pinned lock file, `.spec` cleanup, rename to Proteomics Assistant SaeedLab, `INSTALL.md` (§8.4, §9). |

Uncommitted: the latest `INSTALL.md` edits (§9.6) and this doc.

What in the 2026-11-20 doc is now wrong:

| Old doc says | Now |
|---|---|
| One variable mod per run, None by default; the runner refuses more than one | Any combination, none checked by default; the runner refuses only a non-list or unknown names (§5.2) |
| Several mods at once ran out of GPU memory (user-reported) | All three ran on MPS at 10.2 GB RSS, 5.4× the no-mod time (§5.3) |
| Fragment tolerance for annotation is a fixed 0.1 Da | User-set, default 0.02 Da, or ppm (§6.5) |
| `read_annotated_spectra(scans)` returns matched ions only | Also `theoretical`, `tolerance`; nearest-peak matching; plus `list_identified_scans` (§6.5) |
| Run-dir results can be overwritten by generated code | Write-protected (§7.3) |
| `.spec`: macOS 12.0+, `target_arch` unset, `collect_all('torch')` | macOS 14.0+, `arm64`, torch through its hook, `excludes` and `hooksconfig` (§9.2) |
| PyInstaller may pick the site-packages `proteorift` (unverified risk) | Checked: the vendored copy is in the `.app` (§9.4) |
| 106 tests | 121 tests (§10) |
| `requirements.txt:21` is a stale `ollama_bin` line | Removed; certifi and a pointer to the lock file added (§9.1) |
| App name "Proteomics Assistant" | "Proteomics Assistant SaeedLab" in the window and Dock; files and folders unchanged (§9.3) |
| `ui/main.py:976`, `:729`, `:616`; `code_sandbox.py:475`, profile `:376-398`; `ollama_client.py:582-637`; `workers.py:245`, `:259` | `ui/main.py:979`, `:730`, `:617`; `code_sandbox.py:526`, profile `:416-445`; `ollama_client.py:684-739`; `workers.py:282`, `:296` |
