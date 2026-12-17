# Proteomics Assistant — Project Documentation (2026-11-20)

This doc describes the app as the code stands now. It replaces
`2026-11-05_project-documentation.md`. That doc still uses the old flat
`python_codes/` layout and is out of date in several places (see §12).

**How to read the references.** Every path is relative to `desktop_app/`. Modules of
the app's own package are written without the `src/proteomics_assistant/` prefix, so
`core/paths.py:65` means `src/proteomics_assistant/core/paths.py`, line 65. The
vendored engine is written in full (`src/proteorift/...`). Line numbers are from
2026-11-20. They will drift, so treat them as pointers and search for the symbol
next to them.

**Marked as unverified** in this doc: OOM with several mods at once (§5.4), the
`embedding.weight` (30, 512) shape (§5.1), which `proteorift` copy PyInstaller
collects (§9), and the UI and sandbox profile, which are checked only by the
offline tests, not by hand (§10).

---

## 1. Overview and the architectural rule

A macOS desktop chat app (PyQt6). It runs two peptide-spectrum search engines
locally (SpeCollate, ProteoRift), runs Crux/Percolator for FDR, and lets a local
LLM (`qwen3:14b` through Ollama, `llm/ollama_client.py:19`) explain the results and
analyze the data afterwards.

> **The LLM never does real work. It only classifies intent and explains numbers
> that deterministic code already computed.**

- `llm/router.py:31` `classify_search_intent` only picks one of three buckets:
  chat, specollate or proteorift.
- The searches are fixed code (`search/specollate_runner.py`,
  `search/proteorift_runner.py`). FDR comes from the real Crux binary
  (`search/percolator_runner.py:153`). The model only sees the JSON result
  (`ui/main.py:976` `_on_search_finished` builds the prompt from it).
- Code the model writes runs in a sandboxed subprocess (`sandbox/code_sandbox.py:475`
  `run_code`, §7). Only the real stdout and the files that run wrote count.
- `sandbox/claim_guard.py:214` `find_violations` checks the model's final text
  against the real files (regex only, no LLM). See §6.4.
- Scan numbers for "pick N random spectra" are chosen by the app from the real file,
  not by the model (`ui/main.py:645` `_random_scan_note`).

New features must stay on this side of the line.

## 2. Layout and how to run

### 2.1 Folders

| Path | What it is |
|---|---|
| `run.py` | Dev launcher and PyInstaller entry. Puts `src/` on `sys.path` (`run.py:10`). |
| `src/proteomics_assistant/` | The app package, imported by absolute name. |
| `src/proteorift/` | ProteoRift 1.2.3, vendored, with the variable-mod changes (§4.2, §5). |
| `tests/` | Offline test suite (§10). `tests/README.md` is in Russian. |
| `scripts/prepare_bundle_assets.py` | Fills `resources/models` and `resources/sample_data` before a build. |
| `resources/` | Bundled weights and sample data (gitignored). |
| `docs/reports/`, `docs/prompts/` | Dated reports and the task prompts. |
| `mini_contexts_session/` | Session handoffs (e.g. the ProteoRift mods measurements). |
| `data/`, `scratch/` | Gitignored test data and one-off scripts/measurements. |
| `ProteomicsAssistant.spec`, `pyproject.toml`, `requirements.txt` | Packaging (§9). |

### 2.2 Package modules (32 files, without `__init__.py`)

| Folder | Modules |
|---|---|
| top level | `app_launcher.py` (real entry point), `__main__.py` (`python3 -m proteomics_assistant`) |
| `core/` | `paths`, `bundled_assets`, `verified_download`, `run_history`, `uninstaller`, `engines`, `json_files`, `processes`, `real_paths` |
| `llm/` | `ollama_client`, `ollama_manager`, `router`, `workers` |
| `search/` | `search_common`, `specollate_runner`, `specollate_patch`, `proteorift_runner`, `percolator_runner`, `crux_manager`, `output_capture` |
| `sandbox/` | `code_sandbox`, `claim_guard`, `mgf_spectra`, `psm_spectra` |
| `ui/` | `main` (MainWindow), `widgets`, `theme`, `start_window`, `setup_window`, `restore_dialog` |

Small shared helpers (added 2026-11-09, commit afdd7a4):
- `core/engines.py:9-11`: `DISPLAY_NAMES`, `ENGINE_KEYS`, `DEFAULT_ENGINE = "specollate"`.
- `core/json_files.py:9` `read_json`.
- `core/processes.py:6` `terminate_then_kill`.
- `core/real_paths.py:6` `abs_and_real_paths`. No Qt import, so `claim_guard` stays light.

### 2.3 Commands

```bash
# from desktop_app/
python3 run.py                                # start window -> setup window -> main window
python3 -m compileall -q src scripts run.py   # after every edit
python3 -m unittest discover -s tests -v      # offline tests, no Ollama needed
python3 scripts/prepare_bundle_assets.py      # before a build

# from desktop_app/src/
python3 -m proteomics_assistant               # same as run.py
python3 -m proteomics_assistant.ui.main       # main window only (ui/main.py:1078), needs Ollama on 11434
```

Importing `proteorift` creates `./output_dir` in the current directory
(`src/proteorift/run_search.py:28-29`). `output_dir/` is gitignored. Delete it if it
shows up.

## 3. Architecture and main flows

### 3.1 Startup (`app_launcher.py`)

1. **`--run-sandbox-script <path>`** (`app_launcher.py:22-26`). This runs before any
   Qt or Ollama import. It `exec`s the script and exits. The frozen app uses its own
   binary as the sandbox interpreter (§7.2), so this block must stay at the top.
2. Logging to `~/Library/Logs/ProteomicsAssistant/app.log`, a `sys.excepthook` and an
   `atexit` line.
3. When frozen, `os.chdir(paths.data_dir())` (`app_launcher.py:61-64`). A Finder launch
   starts in `/`, which is read-only, and ProteoRift `mkdir`s `output_dir` on import.
4. `main()` (`app_launcher.py:101`): `QApplication`, theme, then the single-instance
   `QLockFile` (`_acquire_single_instance_lock`, `app_launcher.py:90`;
   `setStaleLockTime(0)`, `tryLock(100)`).
5. `paths.remove_stale_search_temp()` (`app_launcher.py:116`), then
   `aboutToQuit → ollama_manager.stop_server` (`app_launcher.py:119-120`).
6. **StartWindow** (`ui/start_window.py:21`): project folder plus two buttons.
   - Launch (`_launch`, `:93`) checks the folder with `paths.project_dir_problem`
     (through `ui/widgets.py:85` `reject_project_dir`), then opens SetupWindow
     (`on_launch`, `app_launcher.py:136`).
   - Delete the App (`_confirm_delete`, `:106`) runs `_UninstallWorker`
     (`app_launcher.py:78`) in a thread (§8.3).
7. **SetupWindow**, `SetupWorker.run` (`ui/setup_window.py:21`), in this order:
   1. `ensure_server_running` (`:24`): **fatal** on failure.
   2. Model check or pull, `qwen3:14b` (~9 GB) (`:28-32`): **fatal**.
   3. `crux_manager.ensure_crux` (`:39`): not fatal. FDR later reports itself unavailable.
   4. `proteorift_runner.ensure_proteorift_weights` (`:45`): not fatal.
8. **MainWindow** (`on_setup_complete`, `app_launcher.py:124`). Then
   `restore_dialog.offer_restore` (`ui/restore_dialog.py:69`) offers past runs
   (`run_history.list_recent_runs`, up to `MAX_RUNS = 40`, `core/run_history.py:17`).

### 3.2 A chat message (`ui/main.py`)

1. `_on_send_clicked` (`:616`) starts the router in a `CallableWorker` with
   `pass_should_stop=True` (`:641`).
2. `_on_router_result` (`:674`):
   - an engine intent opens an `UploadCard` (`:704`);
   - otherwise, with a results folder or a picked file, it starts a tool chat
     (`_analysis_turn` `:729`, `_start_tool_chat` `:806`);
   - otherwise, a plain streamed chat (`StreamChatWorker`, `:724`).

### 3.3 A search

1. `UploadCard` emits `run_requested(mgf, fasta, search_params)` (`ui/widgets.py:697`)
   or `sample_requested(search_params)` (`ui/widgets.py:704`).
2. `_on_run_requested` (`ui/main.py:891`) runs `estimate_runtime_bucket` in a worker,
   then `_start_search` (`:921`). The sample path is `_on_sample_requested` (`:936`).
3. `_launch_search` (`:951`) resets `search_common.current_run_dir` (`:958`) and runs
   `run_captured(…, before=unload_model)` (`:959`). The model is unloaded first to free
   unified memory (`llm/ollama_client.py:627`).
4. The runner (`run_specollate` / `run_proteorift`, picked through `_SEARCH_FUNCTIONS`,
   `ui/main.py:69`) stages the inputs, runs the engine with the MPS fallback, then
   Percolator, and returns the result dict (§4.1).
5. `_on_search_finished` (`ui/main.py:976`) clears the analysis target, shows the
   results card and streams the model's explanation of the JSON.

### 3.4 Analysis of a picked folder or file

- `_on_pick_analysis_file` (`ui/main.py:356`). A picked `.mgf` is indexed at once
  (`mgf_spectra.ensure_index`, `:375-380`). A file that cannot be indexed is not selected.
- The target is saved in `<data>/analysis_target.json` (`ANALYSIS_STATE_PATH`,
  `ui/main.py:108`).
- `_analysis_turn` (`ui/main.py:729-804`) builds the system prompt, the sandbox
  working folder (`_sandbox_dir_for`, `:815`) and, for an `.mgf`, the code prelude
  (`:762`), the read paths (`:765`) and the PSM table if a matching run exists
  (`:767-775`). Details in §6.3.

### 3.5 Stop and quit

- **Stop** (`_on_cancel_clicked`, `ui/main.py:533`) calls `thread.cancel()` on the
  router, chat and explain threads. That aborts the Ollama request and kills a
  running sandbox subprocess (§6.2, §7.2). The turn's history is rolled back.
- **Quit during a search** (`closeEvent` `ui/main.py:569`, `_quit_during_search`
  `:601-614`). In this order: read `current_run_dir`, `kill_running_crux()`,
  `discard_run_dir()`, `stop_server()`, release the lock, log, `os._exit(0)`.
  `os._exit` is needed because PyTorch work cannot be cancelled, and Qt aborts on a
  normal exit with a running QThread.

## 4. Search engines

### 4.1 Shared contract (`search/search_common.py`)

- `pick_device()` (`:65`): `mps`, then `cuda`, then `cpu`.
- `_stage_single_file()` (`:83`): each input gets its own `specollate_stage_*`
  folder in `<cache>/tmp` with **one symlink** to the real file. Both engines glob a
  folder, and MGFs can be several GB, so a link, not a copy.
- `_run_with_mps_fallback()` (`:117-164`) reruns on CPU and writes the reason into
  the result note:
  - before an MPS run, if `ollama_manager.models_in_gpu(wait_seconds=3)` reports any
    model in VRAM (`_GPU_FREE_WAIT_SECONDS`, `:34`). With another model loaded, MPS
    gave different scores on every run, with no error;
  - on an MPS capacity error (`_MPS_CAPACITY_MARKERS`, `:22`);
  - on ProteoRift's "expected a non-empty list of tensors" (`_MPS_EMPTY_RESULT_MARKERS`, `:25`);
  - when Metal printed a GPU out-of-memory line during the run
    (`search/output_capture.py:24` `_MPS_OOM_MARKERS`).
- `empty_result()` (`:104`): failure before a run folder exists, `output_dir: ""`.
- `build_result()` (`:167`) → `_build_result()` (`:212`): runs Percolator when both
  PINs exist, writes `fdr_summary.json`, lists `generated_files`. A failed run that
  wrote no files is removed and gets `output_dir = ""` (`:251-255`,
  `_remove_empty_run_dir` `:259`). It always clears `current_run_dir`.
- `merge_params()` (`:184`), `finish_run()` (`:196`), `check_extensions()` (`:95`).
- `current_run_dir` (`:38`) / `discard_run_dir()` (`:47`): used on quit (§3.5). Only a
  folder inside the workspace is deleted.

Live output (tqdm, crux) is captured at the file-descriptor level by
`search/output_capture.py:72` `run_captured` and shown in `widgets.OutputLogCard`
(`ui/widgets.py:831`).

### 4.2 SpeCollate (`search/specollate_runner.py`)

- Installed from pip (`specollate==1.1.1`, `requirements.txt`).
- `DEFAULT_SEARCH_PARAMS`: 7 ppm, charge 5 (`:64`). The card shows tolerance
  (`TOLERANCE_RANGE`, `ui/widgets.py:515`) and max charge 1–5 (`ui/widgets.py:619`).
- `_reset_specollate_config()` (`:67`) runs before each search. SpeCollate caches its
  parsed `.ini` per process. Without the reset, a 20 ppm search reused an earlier 7 ppm.
- `specollate_patch.apply()` (`search/specollate_patch.py:238`) installs two memory
  fixes (lazy memmap of spectra, streamed embeddings), described at the top of that file.
- `estimate_runtime_bucket()` (`:41`) gives the "size" text before a search.

### 4.3 ProteoRift (`search/proteorift_runner.py`)

- **Vendored** in `src/proteorift/` since 2026-11-16 (commit 3cfab41). It is not an
  optional extra any more. The module docstring (`:3`) still says "optional,
  separately installed": stale (§11).
- `DEFAULT_SEARCH_PARAMS`: 10 ppm, charge 3, `mods: []` (`:58`).
- The card shows tolerance and one variable mod, no charge
  (`_UPLOAD_CARD_OPTIONS`, `ui/main.py:73-81`). ProteoRift's `charge` does not filter
  spectra. It only sets how many `charge-1..N` columns the `.pin` gets; the real
  filter is the fixed `[input] charge: 5` (`src/proteorift/search.py:116`). Comment at
  `:53-57`.
- `_make_searcher()` (`:76`) maps mod names to letters, sets
  `cache_dir = bundled_assets.hf_cache_dir()` and sets `searcher.model_paths` directly,
  so the bundled weights are used and nothing is re-downloaded.
- `run_proteorift()` (`:92`), `run_proteorift_sample()` (`:126`). Both check
  `_mods_error()` (`:64`) **before** a run folder is created.
- An import failure becomes a clean error result (`_IMPORT_ERROR`).
- `ensure_proteorift_weights()` (`:43`) is the setup step.

### 4.4 Percolator and Crux

`search/percolator_runner.py`:
- `run_percolator()` (`:153`) runs `crux percolator` with `Popen` and echoes the output
  into the live log. The handle is kept in `_running_process` (`:40`), so
  `kill_running_crux()` (`:144`) can stop it on quit.
- Parses PSM files by column name (`_read_psms`, `:60`), strips mod brackets from
  peptides (`_MODIFICATION`, `:36`), and builds `fdr_table` at
  `FDR_LEVELS = (0.01, 0.05, 0.10)` (`:32`, `_summarize` `:90`).
- Every failure returns `{"available": False, "error": ...}` (`_failure`, `:43`).

`search/crux_manager.py`:
- Crux **4.3.2 x86_64** (`CRUX_VERSION`, `:23`), checked with `ARCHIVE_SHA256`
  (`:29`), run under Rosetta through a launcher script. The arm64 build segfaults in
  Percolator. This is deliberate, do not "fix" it.
- Lookup (`find_crux`, `:50`): `CRUX_BIN`, then the app's own verified install, then
  `crux` on PATH. `_runs()` (`:41`) checks it.
- `_safe_extract()` (`:96`) rejects zip entries that escape the folder and symlinks.
- `ensure_crux()` (`:148`) caches the last good path for the session.
  `forget_confirmed()` (`:142`) clears it after a crux failure.

### 4.5 PIN `ScanNr` and `ExpMass`

- **SpeCollate:** `ScanNr` is the 0-based position of the spectrum among the `.mgf`
  blocks SpeCollate kept (blocks with ≥ 10 peaks). `ExpMass` is the neutral precursor
  mass. `sandbox/psm_spectra.py:3-10` relies on this and checks every match by mass.
- **ProteoRift:** `ScanNr` is the spectrum index (`l_spec_idx`,
  `src/proteorift/src/atlespredict/postprocess.py:62`). The `ExpMass` column holds the
  **charge**, not a mass (`postprocess.py:63-65`: `spec_mass = spec_charges[...]`).
  Seen in a real run: `ExpMass` values are only 2, 3, 4, 5. So `dM`/`absdM` are wrong
  too, and `psm_spectra` never matches a ProteoRift run (checked:
  `_run_matches` is False for the ProteoRift run `2026-11-16_00-32-26` and True for the
  SpeCollate run `2026-11-09_14-27-12`). The same code is in the site-packages 1.2.3
  copy, so this is upstream behaviour. Its effect on Percolator's FDR was not
  measured. See §11.

## 5. Variable modifications (ProteoRift)

### 5.1 Vendored mechanics

- `config.AAMass` (`src/proteorift/src/atlesconfig/config.py:17`) always keeps every
  letter, including the mod letters `o`, `c`, `a`, `p`. `ModCHAR` (`config.py:69`) maps
  masses to letters. `config.Mods` (`config.py:81-85`) lists the three variable mods:
  `o` on M, `a` on `nt`, `p` on S/T/Y.
- The peptide vocabulary is `['_PAD'] + AAMass keys`
  (`src/proteorift/src/atlespredict/pepdataset.py:27`), so 25 entries now. The model is
  built with `vocab_size=30` (`src/proteorift/run_search.py:143`). Do not filter
  `AAMass` or `ModCHAR`, or the letter indices change. The weights' `embedding.weight`
  shape (30, 512) is taken from the task prompt
  (`docs/prompts/2026-11-15_proteorift_mods_ui.md:29`), **not checked** here.
- `ProteoRiftSearch(mods=...)` (`src/proteorift/search.py:52`) takes letters. Unknown
  letters raise `ValueError` (`:67-71`).
- The generated config sets `use_mods: {bool(self.mods)}` (`search.py:117` and `:176`),
  `num_mods: 1` (`:136`) and `pep_batch_size: 2048` (`:130`).
- `_selected_mods()` (`search.py:28-36`) narrows `config.Mods` to the chosen letters
  for one search and restores the full list (`_ALL_MODS`, `:24`) in `finally`, even
  after an error. It wraps the search at `search.py:261` and `:326`.
- `load_peps()` (`pepdataset.py:163`) reads `config.Mods` at call time (`:170`) and
  rewrites every `C` to `Cc` (fixed carbamidomethyl, `:196`). `add_mods()` (`:150`)
  and `apply_mod()` (`:129`) make the variants.

### 5.2 App side

- `UploadCard.MOD_CHOICES` (`ui/widgets.py:519-524`): None, Oxidation (M),
  Acetyl (N-term), Phospho (S/T/Y). None is the default. The tooltip is
  `MOD_TOOLTIP` (`ui/widgets.py:525`).
- `search_params()` (`ui/widgets.py:641`) puts `mods: []` or `mods: [key]` (`:652`).
- `proteorift_runner.MOD_LETTERS` (`:61`) maps `oxidation/acetyl/phospho` to
  `o/a/p`. `_mods_error()` (`:64`) refuses a non-list, more than one mod, or an
  unknown name.
- A test checks that the card keys are the runner's names
  (`tests/test_reliability.py:912` `ModChoiceTests`).

### 5.3 Measured cost (drosophila)

Data: `data/160829_S_HPFG_01_04_dil1_10.mgf` + `data/drosophila-peptidome.fasta`.
Run on 2026-11-16 by `scratch/proteorift_measure.py`, which calls
`proteorift_runner.run_proteorift` (`scratch/proteorift_measure.py:106-112`), the same
path as the app without the UI. 10 ppm, charge 3. Every run stayed on MPS, no CPU
fallback.

Sources: `scratch/summary_s3_*.json` (all columns except RSS) and
`scratch/log_s3_*.txt` (`/usr/bin/time -l`, "maximum resident set size").

| Mod | Target DB | ×DB | Target PSMs | q ≤ 0.01 | q ≤ 0.05 | q ≤ 0.10 | Unique peptides (q ≤ 0.05) | Mod PSMs (q ≤ 0.05) | Search time (s) | Max RSS (GB) |
|---|---|---|---|---|---|---|---|---|---|---|
| None | 341,937 | 1.00 | 6,002 | 0 | 533 | 696 | 527 | 0 | 293.7 | 7.76 |
| Oxidation (M) | 472,165 | 1.38 | 6,753 | 0 | 447 | 692 | 445 | 0 | 399.4 | 7.73 |
| Acetyl (N-term) | 671,912 | 1.97 | 7,135 | 0 | 488 | 698 | 484 | 4 | 534.6 | 6.34 |
| Phospho (S/T/Y) | 1,285,923 | 3.76 | 7,002 | 0 | 449 | 705 | 445 | 2 | 1220.2 | 8.32 |

- Search time is `wall_seconds` of the search call. RSS is in 10⁹ bytes. It is the
  process RSS; how much MPS GPU memory it includes was not checked.
- Rows with the mod in `target.pin`: Oxidation 3,590 of 55,375; Acetyl 8,302 of
  60,087; Phospho 13,735 of 65,520.
- Examples of modified PSMs at q ≤ 0.05: `M[42.010565]DFLFGSR` (Acetyl),
  `C[57.02146]RPTFS[79.966331]PPQENQHVPSTFTALSQHKDKSR` (Phospho).
- q ≤ 0.01 is empty in every run, with or without mods.

**Sample dataset: smoke test only.** It has no confident PSMs, so it shows only that
the path runs.

| Mod | Target DB | Target PSMs | q ≤ 0.01 / 0.05 / 0.10 | Search time (s) | Max RSS (GB) |
|---|---|---|---|---|---|
| None | 97 | 32 | 0 / 0 / 0 | 58.9 | 6.98 |
| Oxidation (M) | 146 | 32 | 0 / 0 / 0 | 56.6 | 6.88 |

### 5.4 Why one mod per run

- DB size and search time grow with each mod (table above).
- With several mods at once (`o+a`: 802,140 peptides; `o+a+p`: 1,746,126) the search
  ran out of GPU memory. **This is reported by the user, not measured here**
  (`docs/prompts/2026-11-15_proteorift_mods_ui.md:32-36`).
- So the card allows at most one, None by default, and the runner refuses more.

### 5.5 Acetyl limitation

`apply_mod()` skips `nt` when `pep[1].islower()` (`pepdataset.py:136`). Every `C` is
already `Cc` (`:196`), so peptides that start with C never get N-terminal acetyl. On
drosophila that is about 3% of peptides
(`mini_contexts_session/2026-11-14_proteorift-vendor-mods-stage0-2-handoff.md:27-29`).
It was accepted and left unchanged on purpose.

## 6. LLM layer (`llm/`)

### 6.1 Model settings (`llm/ollama_client.py`)

- `MODEL_NAME = "qwen3:14b"` (`:19`). Host from `_host`, default 11434 (`:23`),
  switched by `set_host()` (`:27`).
- `NUM_CTX = 16384` (`:221`). `THINK = False` (`:227`), passed on every call (`:200`).
- Prompts: `CHAT_SYSTEM_PROMPT` (`:251`), `ROUTER_SYSTEM_PROMPT` (`:263`),
  `RESULT_EXPLAIN_SYSTEM_PROMPTS` (`:309`), `ANALYSIS_ADDENDUM_BASE` (`:325`),
  `MGF_ADDENDUM` (`:451`), `PSM_ADDENDUM` (`:509`), `PSM_UNAVAILABLE_NOTE` (`:553`),
  and the tool schema `PANDAS_TOOL` (`:559`). The user words these on purpose. Edit
  them carefully.

### 6.2 Calls, timeouts and Stop

- Calls: `stream_chat()` (`:582`), `chat_once()` (`:618`), `chat_with_tools()` (`:637`).
  All three stream internally through `_chat_chunks()` (`:183`) and
  `_collect_stream()` (`:592`), so they can be stopped.
- `_chat_chunks` uses its own httpx client with `trust_env=False` (`:191`): no proxy or
  netrc settings for this local connection.
- Timeouts (`:42-45`): connect 5 s, write 60 s, first chunk 600 s, gap between chunks
  300 s. The comment (`:30-41`) says they are **estimated, not measured**, and Stop
  does not wait for them. A hit raises `ModelTimeout` (`:52`).
- `CancelToken` (`:56`): `cancel()` shuts down the socket of every request under the
  token. The blocked worker wakes at once and raises `RequestCancelled` (`:48`).
- `unload_model()` (`:627`) frees the model's memory before a search (best effort).

### 6.3 Router and workers

- `llm/router.py`: `HISTORY_WINDOW = 6` (`:12`) messages plus the new one, reply
  capped at `ROUTER_NUM_PREDICT = 8` tokens (`:15`). `_parse_intent` (`:20`) falls back
  to chat.
- `llm/workers.py`:
  - `CancellableMixin` (`:19`) holds the `CancelToken`.
  - `CallableWorker` (`:39`) runs any function. With `pass_should_stop=True` it passes
    the token as `should_stop` (`:45-53`).
  - `StreamChatWorker` (`:66`): streamed chat and result explanations.
  - `ToolChatWorker` (`:97`): up to `MAX_TOOL_ROUNDS = 3` (`:119`) rounds of
    `chat_with_tools` → `run_code`. It passes `code_prelude` and `read_paths` to the
    sandbox. For a raw `.mgf`, `require_explicit_selection` blocks any tool call until a
    user message names a scan number or TITLE (`:178`, `_has_explicit_selection` `:233`).
    `ATTACHMENT_NOTE_PREFIX` (`:16`) keeps digits in an attached path from counting.

### 6.4 Claim guard

`_finalize()` (`llm/workers.py:245`) runs `claim_guard.find_violations()`
(`sandbox/claim_guard.py:214`) on the final text. It flags a `.csv/.png/.jpg` name
that is not a known file (`KnownFiles`, `:75`), or a known file described as created
this turn when it was not. On a violation, `_request_correction()` (`:259`) asks once
with tools off. If that fails too, the reply is replaced by a fixed statement of the
real files. The wording checks are bounded English heuristics (docstring,
`claim_guard.py:1-17`).

### 6.5 MGF and PSM helpers for the sandbox (`sandbox/`)

`mgf_spectra.py` (added 2026-11-16, commit 9c00cba):
- `scan_number()` (`:27`): `SCANS=` first (a range uses its first number), then a TPP
  title `<run>.<scan>.<scan>.<charge>` with both numbers equal, then `scan=<n>`.
- The index lives at `<cache>/mgf_index/<sha1[:16]>.json` (`index_path_for`, `:41`).
  `_build_index()` (`:53`) stores byte offsets per scan and one
  `[scan, pepmass, charge, peaks]` entry per block. `_load_index()` (`:94`) rebuilds it
  when `_INDEX_VERSION` (`:24`), mtime or size changes.
- `ensure_index` (`:116`), `scan_numbers` (`:120`), `blocks` (`:125`).
- `sandbox_prelude()` (`:181`) defines `read_spectra(scans)` inside the sandbox
  script. It is stdlib only, so it also works in the frozen app. It refuses to read if
  the `.mgf` changed after indexing.

`psm_spectra.py`:
- `find_matching_run()` (`:67`) takes the newest past run whose first
  `RUN_CHECK_ROWS = 200` PIN rows agree in mass with this `.mgf` (at least
  `RUN_MATCH_FRACTION = 0.95`, tolerance `MASS_TOLERANCE_DA = 0.02`, `:22-26`).
- `_build_table()` (`:77`) joins Percolator PSMs to PIN rows and drops rows whose mass
  does not match (`_mass_matches`, `:36`).
- `ensure_psm_file()` (`:101`) caches the table in `<cache>/psm_index/`.
- `sandbox_prelude()` (`:180`) defines `read_annotated_spectra(scans)` (`:145`): the
  spectrum plus peptide, q-value, proteins and matched b/y ions (fragment tolerance
  0.1 Da, `:133`).
- Works only with SpeCollate runs today (§4.5).

### 6.6 Ollama server (`llm/ollama_manager.py`)

- `ensure_server_running()` (`:237`):
  1. the user's server on `USER_HOST` (`:35`) if it is ≥ `MIN_OLLAMA_VERSION` 0.9.0 (`:41`);
  2. else the user's binary, if new enough;
  3. else the **private Ollama** `PRIVATE_OLLAMA_VERSION = "0.34.4"` (`:43`), checked
     against `PRIVATE_OLLAMA_SHA256` (`:46`), extracted with `filter="data"` (`:168`,
     `install_private_ollama` `:156`), on port `PRIVATE_PORT = 11435` (`:36`).
     `_private_env()` (`:222`) drops every `OLLAMA_*` variable and sets its own
     `OLLAMA_HOST`, `OLLAMA_MODELS` and `HOME`.
- Startup wait: up to 30 s (`_STARTUP_TIMEOUT_SECONDS`, `:48`).
- `models_in_gpu()` (`:271`) asks `/api/ps` (used by the MPS fallback, §4.1).
- `stop_server()` (`:289`) stops only a server this process started.
  `kill_leftover_private_server()` (`:299`) handles one left from an unclean exit.
- `pull_model_with_progress()` (`:325`) records when the model was pulled into the
  user's Ollama, so `remove_model_from_user_ollama()` (`:339`) removes only that.
- `describe_failure()` (`:396`) turns crashes and connection errors into a plain message.

## 7. Code sandbox and its threat model (`sandbox/code_sandbox.py`)

### 7.1 Checks before running

`run_code(code, run_dir, timeout=30, read_paths=None, should_stop=None, prelude="")`
(`:475`). In order:
1. `code` must be a string (`:496`).
2. `run_dir` must exist and be inside the workspace.
3. `/usr/bin/sandbox-exec` must exist (`:504`). If not, the code is **not run**
   (fail closed).
4. Markdown fences are stripped (`:507`).
5. `_check_imports()` (`:287`), using `ast.walk`:
   - imports must be in `ALLOWED_IMPORTS` (`:43`): pandas, numpy, json, math,
     statistics, re, collections, itertools, ast, datetime, functools, heapq, bisect,
     decimal, fractions, textwrap, string, random, matplotlib;
   - bare-name calls to `__import__`, `eval`, `exec`, `compile` are rejected
     (`_DANGEROUS_CALLS`, `:57`). `builtins.eval(...)` is not caught by this check;
   - a syntax error is retried once through `_parse_with_autofix()` (`:198`):
     `_autofix_bare_escapes()` (`:87`) and `_autofix_fstring_backslash()` (`:136`);
   - `_recolor_invisible()` (`:232`) rewrites white or black plot colors to
     `tab:orange` / `tab:purple` (`:213-214`). Text calls are left alone (`:212`).

### 7.2 Running

- `_RUNNER_TEMPLATE` (`:324`) sets rlimits in the child (`RLIMIT_NOFILE 256`,
  `RLIMIT_FSIZE 2 GiB`, `RLIMIT_CPU timeout+5`; a failure to set one is ignored), then
  the `{prelude}`, then the model's code inside `try`. An uncaught exception prints
  `SANDBOX_ERROR` and the traceback.
- Command: `SANDBOX_EXEC -p <profile>` (`:343`) plus `sys.executable -I <script>` in
  dev, or `sys.executable --run-sandbox-script <script>` when frozen (§3.1).
- `_run_subprocess()` (`:454`) polls every 0.1 s. It kills the process on timeout
  (30 s, `DEFAULT_TIMEOUT_SECONDS`, `:61`) or as soon as `should_stop()` is true.
- A cancelled run returns a failure **without** its output (`:551`). Covered by
  `tests/test_reliability.py:1408` `SandboxCancelTests`.
- After the run: `files_written` comes from an mtime diff (`:520`), so a same-name
  overwrite counts. More than `MAX_IMAGES_PER_CALL = 20` images fails the call
  (`:63`, `:573`). stdout is capped at 8000 characters (`:62`). Empty stdout on success
  gets a warning note (`:589`).

### 7.3 Profile, environment, working folder

- `_sandbox_profile()` (`:376-398`):
  ```
  (version 1)
  (allow default)
  (deny network*)
  (deny process-fork)
  (deny process-exec*)
  (allow process-exec (literal <sys.executable>))
  (deny mach-lookup)
  (deny appleevent-send)
  (deny file-read* (subpath "/Users") (subpath "/Volumes") (subpath "/private/var/folders") (subpath "/private/tmp"))
  (allow file-read-metadata)
  (allow file-read* <runtime paths> <work dir> <scratch> <read_paths>)
  (deny file-write*)
  (allow file-write* <work dir> <scratch> (literal "/dev/null"))
  ```
  Runtime paths come from `_runtime_read_paths()` (`:361`): `sys.prefix`,
  `sys.base_prefix`, `sys.exec_prefix`, the interpreter folder, site-packages, and
  `_MEIPASS` plus the `.app` when frozen. Each is added as given and resolved.
- `_sandbox_env()` (`:401`): nothing is inherited. `PATH=/usr/bin:/bin`; `HOME`,
  `TMPDIR`, `MPLCONFIGDIR` under `<cache>/sandbox`; `LANG`/`LC_ALL=en_US.UTF-8`;
  `MPLBACKEND=Agg` (without it `plt.show()` hangs forever); `PYTHONNOUSERSITE=1`;
  `PYTHONDONTWRITEBYTECODE=1`.
- `working_dir_for()` (`:426`): a folder inside the workspace is used as is. For one
  outside, a mirror `<workspace>/analyses/<name[:60]>-<sha1[:10]>` holds symlinks to
  the source entries, and the source becomes a read path. The same source always gets
  the same mirror.
- For an `.mgf`, the app also passes the `.mgf`, its index and the PSM file as read
  paths (`ui/main.py:765-775`).

### 7.4 Threat model

The sandbox is for a model that makes mistakes but cooperates. It is **not** a
boundary against an attacker.
- The AST check is a guard rail. It can be bypassed (e.g. through attribute access).
- The Seatbelt profile blocks network, new processes, reads of user and temp folders,
  and writes outside the work and scratch folders. It starts from `(allow default)`,
  so `/etc`, `/System`, `/usr`, `/Library` stay readable, and file metadata is
  readable everywhere.
- rlimit failures are ignored.
- Apple has deprecated `sandbox-exec`. It still works on current macOS. If it goes
  away, the app stops running generated code; it does not run it unsandboxed.
- The profile is checked by the offline tests only. It was not probed by hand for this
  doc.

## 8. Storage (`core/paths.py`)

### 8.1 Folders

Importing `paths` sets the Qt application name to `ProteomicsAssistant` (`APP_NAME`,
`:25`) and the organization to `""`, so the folders do not get an `<org>/` level.

| What | Where | Ref |
|---|---|---|
| data | `~/Library/Application Support/ProteomicsAssistant` | `data_dir`, `:47` |
| cache | `~/Library/Caches/ProteomicsAssistant` | `cache_dir`, `:51` |
| logs | `~/Library/Logs/ProteomicsAssistant` (`app.log`, `ollama_serve.log`) | `logs_dir`, `:55` |
| workspace | `<data>/workspace` | `:61` |
| search runs | `<workspace>/{specollate,proteorift}/runs/<%Y-%m-%d_%H-%M-%S>/` | `new_run_dir`, `:78`; format `:35` |
| spectrum images | `<workspace>/spectra_graphs/<timestamp>/` | `new_spectra_dir`, `:82` |
| sandbox mirrors | `<workspace>/analyses/` | `analysis_mirrors_dir`, `:87` |
| Crux | `<data>/crux/` | `crux_dir`, `:92` |
| private Ollama | `<data>/ollama/` | `ollama_dir`, `:96` |
| settings | `<data>/settings.ini` (INI, not the plist) | `settings`, `:164` |
| lock | `<data>/app.lock` | `lock_file_path`, `:121` |
| analysis target | `<data>/analysis_target.json` | `ui/main.py:108` |
| temp | `<cache>/tmp` | `temp_dir`, `:100` |
| sandbox scratch | `<cache>/sandbox` | `sandbox_scratch_dir`, `:117` |
| MGF index | `<cache>/mgf_index/` | `sandbox/mgf_spectra.py:41` |
| PSM tables | `<cache>/psm_index/` | `sandbox/psm_spectra.py:101` |
| HF fallback downloads | `<cache>/huggingface` | `core/bundled_assets.py:65` |
| bundled resources | `desktop_app/resources` in dev, `_MEIPASS` when frozen | `resources_dir`, `:133` |

Nothing is written to `~/Downloads`. `legacy_paths()` (`:149`) lists where old
versions wrote, including `~/.cache/proteorift` (`:157`). Only the uninstaller uses it.

### 8.2 Project folder

- Default `~/Documents/ProteomicsAssistant`. Results get there only through
  "Save to project folder" (`ui/widgets.py:725` `SaveToProjectRow` →
  `paths.export_to_project`, `:219`). The workspace layout is kept, symlinks are
  skipped.
- `project_dir_problem()` (`:179`) rejects the app's own data, cache or logs folders
  and anything inside them. "Delete the App" removes those, and the project folder is
  the one thing it keeps. Checked in the StartWindow and in
  `ui/main.py:831` `_on_change_project_folder`.
- `is_inside_workspace()` (`:65`) resolves symlinks before comparing.

### 8.3 Cleanup and uninstall

- `remove_stale_search_temp()` (`:104`) deletes `specollate_stage_*` and
  `specollate_patch_*` in `<cache>/tmp` at startup, after the lock is taken.
- Left behind after quitting mid-search: the engines' own `specollate_prep_*`,
  `proteorift_prep_*` and `tmp*.ini` in the system `$TMPDIR`
  (`src/proteorift/search.py:181`, `:237`). The app does not manage them.
- `core/uninstaller.py`: `planned_removals()` (`:21`) lists the data, cache and logs
  folders and the legacy paths (`:24`) **before** deleting anything, and never the
  project folder. `uninstall()` (`:30`) stops the servers (`:38-39`), removes the
  model from the user's Ollama only if the app pulled it (`:43`), and moves the `.app`
  to the Trash when frozen (`:59`).

### 8.4 Bundled assets and downloads

- `core/bundled_assets.py`: `ASSETS` (`:16`) lists the HuggingFace files with pinned
  revisions and SHA-256: ProteoRift weights, SpeCollate weights, the sample FASTA and
  two sample MGFs. Getters: `proteorift_weights()` (`:79`), `sample_data()` (`:90`),
  `describe()` (`:101`). Missing files (dev only) download into `<cache>/huggingface`.
- `core/verified_download.py`: `download()` (`:33`) hashes while writing and deletes the
  file on a mismatch. `download_checked()` (`:52`). `is_verified()` (`:67`) and
  `mark_verified()` (`:74`) handle `.verified` markers.

## 9. Packaging

- `ProteomicsAssistant.spec`:
  - Entry `run.py` with `pathex=['src']` (`:36-38`).
  - Every `proteomics_assistant.*` module is a hiddenimport, globbed from
    `src/proteomics_assistant` (`:14-21`). New modules are picked up automatically.
  - `collect_all` for specollate (`:22`), torch, huggingface_hub, ollama,
    proteorift (`:30`) and matplotlib.
  - Data: `resources/models → models`, `resources/sample_data → sample_data` (`:8-11`).
  - Onedir: `COLLECT` (`:68`) + `BUNDLE` (`:77`). Bundle id
    `edu.fiu.pcdslab.proteomicsassistant`, version 1.0.0, macOS 12.0+ (`:81-85`).
  - No Ollama binary is bundled.
- **Unverified risk:** `collect_all('proteorift')` runs in the build interpreter. A
  pip-installed `proteorift` 1.2.3 is still in site-packages on this machine, and its
  `search.py` and `config.py` differ from the vendored copy (checked with `diff -rq`).
  Which copy ends up in the `.app` was not checked. The build was not run.
- `pyproject.toml`: the comment that ProteoRift is vendored (`:20`), its deps including
  `huggingface-hub` (`:22`), the script
  `proteomics-assistant = "proteomics_assistant.app_launcher:main"` (`:30`), and
  `packages.find` under `src` for `proteomics_assistant*` and `proteorift*` (`:32-34`).
- `requirements.txt` pins exact versions (Python 3.12). Line 21 still says the Ollama
  server is a "bundled binary in resources/ollama_bin/": stale.
- The `.app` must only be built when the user asks for it.

## 10. Testing

Run from `desktop_app/`: `python3 -m unittest discover -s tests -v`. No Ollama, no
search engine and no user storage are needed. Last run: **106 tests, OK, 14.8 s**
(74 in `test_reliability.py`, 32 in `test_shared_helpers.py`).

How isolation works (`tests/README.md`, in Russian):
- `paths._location` is replaced before `ui.main` is imported, so data, cache, logs and
  Documents point to a temp folder (`tests/test_reliability.py:35`, `:50`).
- `QT_QPA_PLATFORM=offscreen`. The Ollama host points to a closed local port, so a
  forgotten stub gives "connection refused".
- `test_reliability.py` replaces both runner modules with stubs before import
  (`:59-67`), so no GPU library loads.

`tests/test_reliability.py`:

| Class | Line | Covers |
|---|---|---|
| `DecodeTests` | 186 | unreadable, missing or BOM `.mgf` picks |
| `MgfSpectraTests` | 241 | MGF index, scan numbers |
| `RecolorTests` | 314 | `_recolor_invisible` |
| `PsmSpectraTests` | 346 | PSM matching by mass |
| `PreviewTests` | 431 | CSV/image previews in analysis cards |
| `GuardTests` | 515 | claim guard |
| `ToolTests` | 546 | `ToolChatWorker` rounds, correction, cancel |
| `OperationTests` | 641 | UI state machine (cards, routing, restore) |
| `ModChoiceTests` | 912 | mod choice in the card |
| `FakeOllama` | 958 | real local HTTP server that hangs, is slow, drops, or returns a tool call |
| `ClientTests` | 1096 | `CancelToken` (`test_cancel_token_aborts_hanging_request`, `:1105`), timeouts (`:1150`) |
| `LiveStopTests` | 1162 | Stop to idle UI within `STOP_LIMIT_S = 2.0` (`:1166`) |
| `QuitTests` | 1393 | closing while a worker is finishing |
| `SandboxCancelTests` | 1408 | Stop kills running sandbox code |
| `StrictGuardTests` | 1433 | stricter claim guard cases |
| `GuardWorkerTests` | 1523 | guard inside `ToolChatWorker` |
| `IsolationTests` | 1562 | tests do not touch real storage |
| `ScientificTests` | 1570 | FDR summaries equal the `HEAD` version, composed prompts |

`tests/test_shared_helpers.py`: `VerifiedDownloadTests` (50), `TerminateThenKillTests`
(90), `PathsTests` (107), `JsonAndHistoryTests` (148), `RealPathTests` (183),
`LlmHelperTests` (215), `RunnerHelperTests` (254), `SpeCollateRunnerTests` (280),
`ProteoRiftRunnerTests` (336), `VendoredProteoRiftSearchTests` (394). The last two
import the real vendored package through `_import_proteorift()` (`:326`), which removes
an `output_dir` it created. They skip if torch/proteorift cannot be imported.

What the tests do **not** cover: a real search, a real Ollama model, a real Crux run,
the look of the UI, and a by-hand probe of the sandbox profile.

## 11. Known issues

ProteoRift and mods:
- Acetyl is not applied to peptides that start with C (§5.5, about 3%).
- `config.Mods` is process-global. `_selected_mods` assumes one search at a time
  (`src/proteorift/search.py:29-31`). The app runs only one search at a time.
- DB size and search time grow with each mod. q ≤ 0.01 is empty on drosophila in every
  run. Several mods at once ran out of GPU memory (user-reported, §5.4).
- ProteoRift writes the charge into the PIN `ExpMass` column, so `dM`/`absdM` are wrong
  and spectrum annotation (`read_annotated_spectra`) never finds ProteoRift results
  (§4.5). Upstream code. The effect on FDR was not measured.
- The weights accept a vocabulary of at most 30 letters (`run_search.py:143`). Now 25.
- When another model holds VRAM, the search runs on CPU, which is much slower (§4.1).

Stale text:
- `search/proteorift_runner.py:3` says ProteoRift is "optional, separately installed".
- `src/proteorift/__init__.py:5` has `__version__ = "1.0.0"`; the vendored code is 1.2.3
  (per `requirements.txt` and `pyproject.toml:20`).
- `requirements.txt:21` still mentions a bundled `resources/ollama_bin/`.

Packaging and platform:
- PyInstaller may pick up the site-packages `proteorift` 1.2.3 instead of the vendored
  one (§9, unverified).
- `sandbox-exec` is deprecated (§7.4).

Runtime:
- Stop now aborts the request on the app side at once (§6.2). Whether a real Ollama
  also stops a long prompt processing (prefill) when the client goes away was not
  measured. If not, the next request may wait behind it.
- Chat history is not trimmed to `NUM_CTX`. It is only cut back after a cancelled turn
  (`ui/main.py:548`, `:1051`). The router uses only the last 6 messages.
- Engine temp files stay in the system `$TMPDIR` after quitting mid-search (§8.3).
- A test run once left an empty `desktop_app/output_dir/` (seen in this session,
  removed). The cause was not traced.
- Old runs under `~/Downloads/...` are not migrated; only the uninstaller deletes them.

Deferred (ask first): a persistent sandbox worker instead of one subprocess per call.

## 12. Change log since 2026-11-05

Commits in `desktop_app/.git`, oldest first.

| Date | Commit | What changed |
|---|---|---|
| 2026-11-06 | 0c9eb6b | Code moved from flat `python_codes/` into the package `src/proteomics_assistant/{core,llm,search,sandbox,ui}`. `run.py` became the entry point. `_autofix_fstring_backslash` added. |
| 2026-11-09 | afdd7a4 | Reliability fixes: `CancelToken` and request timeouts (§6.2), sandbox code killed on Stop (`_run_subprocess`, §7.2), rewritten claim guard (`KnownFiles`), shared helpers `engines`, `json_files`, `processes`, `real_paths`, and the test files with `tests/README.md`. |
| 2026-11-16 | 3cfab41 | ProteoRift vendored in `src/proteorift/`. One variable mod per run in the upload card (§5). |
| 2026-11-16 | 9c00cba | `mgf_spectra` and `psm_spectra` (§6.5): MGF index, `read_spectra` and `read_annotated_spectra` in the sandbox through `prelude`. Chat and worker changes, more tests. |
| 2026-11-20 | 2e264cc | Docs: ProteoRift vendoring and mods prompts, handoff. |

What in the 2026-11-05 doc is now wrong:

| Old doc says | Now |
|---|---|
| Code in `python_codes/`, 25 flat modules | Package in `src/proteomics_assistant/`, 32 modules (§2.2) |
| `.spec` entry `python_codes/app_launcher.py`, `pathex=['python_codes']` | `run.py`, `pathex=['src']` (§9) |
| pyproject script `app_launcher:main`, flat `py-modules` | `proteomics_assistant.app_launcher:main`, `packages.find` (§9) |
| `python3 main.py` for development | `python3 -m proteomics_assistant.ui.main` from `src/` (§2.3) |
| `huggingface_hub` not listed as a dependency | listed in `pyproject.toml:22` and `requirements.txt` |
| ProteoRift is an optional, separate install | vendored (§4.3) |
| ProteoRift card shows tolerance only | tolerance and one variable mod (§5.2) |
| PIN `ScanNr` is not used anywhere | used by `psm_spectra` for SpeCollate runs, checked by mass (§4.5) |
| `run_code(code, run_dir, timeout=30, read_paths=None)` | also `should_stop` and `prelude` (§7.1) |
| Syntax autofix is `_autofix_bare_escapes` only; no recolor | also `_autofix_fstring_backslash`, plus `_recolor_invisible` (§7.1) |
| Stop does not kill sandbox code that is already running | it is killed (§7.2) |
| MGF scan numbers: `_block_scan_number` + `lru_cache` in `main.py` | `mgf_spectra.scan_number` and an on-disk index (§6.5) |
| `ollama_client.py:14–34`, `:382–397`; `paths.py:168`; `main.py:135`, `:528–567`; `search_common.py:222–227`; profile `:355–377` | now `ollama_client.py:19-45`, `:592`; `paths.py:179`; `main.py:108`, `:569-614`; `search_common.py:251-255`; profile `code_sandbox.py:376-398` |
| `requirements.txt:18` is the stale `ollama_bin` line | it is now line 21 |
