# Proteomics Assistant — Project Documentation (2026-11-05)

A from-the-code description of the app as it is now, in `desktop_app/python_codes/`
(25 flat modules, listed in `desktop_app/pyproject.toml`). It replaces
`2026-10-17_project-documentation.md`, which is out of date on several points:
the model (now `qwen3:14b`, not `qwen2.5:14b-instruct`), storage (nothing goes into
`~/Downloads` any more), Ollama (no binary bundled in the app), the sandbox (now
OS-level, via `sandbox-exec`) and packaging (now onedir). Line numbers below are
as of this date. They will drift, so treat them as pointers.

## 1. What this app is

A macOS desktop chat app (PyQt6). It runs two peptide-spectrum search engines
(SpeCollate, ProteoRift) locally, runs Crux/Percolator for FDR, and lets a local
LLM explain the results and analyze the data afterwards. One rule shapes the
design:

> **The LLM never does real work. It only classifies intent and explains
> numbers that deterministic Python already computed.**

- `router.py` only puts a message into one of three buckets (chat / specollate /
  proteorift). The searches are fixed code (`specollate_runner.py`,
  `proteorift_runner.py`).
- FDR comes from the real Crux binary (`percolator_runner.py`). The LLM only sees
  the resulting JSON summary.
- Code the LLM writes (pandas/matplotlib analysis) runs in a sandboxed subprocess
  (`code_sandbox.py`, §8). Only the real stdout and the files it wrote count; the
  model's own account of what happened does not.

Model settings (`ollama_client.py:14–34`):
- `MODEL_NAME = "qwen3:14b"`
- `NUM_CTX = 16384`
- `THINK = False`: hidden reasoning is off for every call. Benchmarked on qwen3:14b,
  this gave the same results, with about 0.5 s instead of about 12 s per router
  call and 1.5–4× faster tool turns.

## 2. Storage (`paths.py`)

All paths are decided in `paths.py`. Importing it sets the Qt application name to
`ProteomicsAssistant` and the organization name to `""`. The empty organization is
deliberate, so the folders do not become `<org>/ProteomicsAssistant`. Folders come
from `QStandardPaths` and are created when first asked for.

| What | Where |
|---|---|
| `data_dir()` | `~/Library/Application Support/ProteomicsAssistant` |
| `workspace_dir()` | `<data>/workspace` |
| search runs | `<data>/workspace/{specollate,proteorift}/runs/<%Y-%m-%d_%H-%M-%S>/` (`new_run_dir`) |
| spectrum images | `<data>/workspace/spectra_graphs/<timestamp>/` (`new_spectra_dir`) |
| sandbox mirrors | `<data>/workspace/analyses/` (`analysis_mirrors_dir`, §8) |
| Crux | `<data>/crux/` |
| private Ollama | `<data>/ollama/{bin,models,home,serve.pid}` |
| settings | `<data>/settings.ini` (INI format, not the macOS plist) |
| single-instance lock | `<data>/app.lock` |
| chat analysis target | `<data>/analysis_target.json` (`main.py:135`) |
| `cache_dir()` | `~/Library/Caches/ProteomicsAssistant` |
| temp | `<cache>/tmp` (search staging, download archives) |
| sandbox scratch | `<cache>/sandbox` (HOME/TMPDIR/MPLCONFIGDIR of sandboxed code) |
| HF fallback downloads | `<cache>/huggingface` (`bundled_assets.hf_cache_dir`) |
| `logs_dir()` | `~/Library/Logs/ProteomicsAssistant` (`app.log`, `ollama_serve.log`) |

The keys in `settings.ini` are `project_dir` and
`ollama/pulled_model_into_user_ollama`.

**Nothing is written to `~/Downloads`.** `legacy_paths()` lists where earlier
versions wrote (`~/Downloads/{specollate_test,proteorift_test,spectra_graphs}`,
`~/.cache/proteorift`). Only the uninstaller uses this list. Old runs there are
not migrated.

### Project folder and "Save to project folder"

The project folder defaults to `~/Documents/ProteomicsAssistant` and is chosen
in the StartWindow or with the main window's project button. Results get there
only when the user clicks **"Save to project folder"** (`widgets.SaveToProjectRow`,
shown on the results card and the analysis cards). That button calls
`paths.export_to_project(source, relative_dest)`:
- The workspace-relative layout is kept, e.g. `specollate/runs/<ts>/`, so saving
  twice merges instead of duplicating.
- Symlinks are skipped. In mirror folders they point at the user's own files,
  which are already outside the app.

**`project_dir_problem(path)`** (`paths.py:168`) rejects a project folder that is
one of the app's data, cache or logs folders, or inside one of them. "Delete the
App" removes those folders, and the project folder is the one thing it promises to
keep.
- How it checks: the path is `resolve()`d, then every existing ancestor is compared
  with the app folders by `(st_dev, st_ino)`. This also catches differently-cased
  names on macOS's case-insensitive disk.
- Ancestors that do not exist yet are skipped.
- A folder that merely contains the app folders (`~`, `~/Library`) is allowed.
- It is checked in the StartWindow (on browse and again on Launch, which also
  covers a bad value saved by an older version) and in
  `main._on_change_project_folder`.

### Temp leftovers

`paths.remove_stale_search_temp()` deletes `specollate_stage_*` / `specollate_patch_*`
folders in `<cache>/tmp`. These are left behind when the app quit mid-search and
the `finally` block never ran. It is called once at startup, right after the
single-instance lock is acquired, so no running search can own them. The staging
folders hold only symlinks, so `rmtree` removes the links, never the user's files.

Still left behind after quitting mid-search: the engines' own
`specollate_prep_*` / `proteorift_prep_*` folders and `tmp*.ini` files in the
**system** `$TMPDIR`. The engines create these themselves; the app does not
manage them.

## 3. Startup (`app_launcher.py`, `start_window.py`, `setup_window.py`)

Order in `app_launcher.py`:
1. **`--run-sandbox-script <path>` block (lines 22–26)**, before any Qt or Ollama
   import. It `exec`s the script and exits. This lets the frozen binary serve as
   the sandbox's interpreter (§8). It must stay at the top.
2. Logging to `~/Library/Logs/ProteomicsAssistant/app.log`, a `sys.excepthook`
   and an `atexit` log line. A windowed app has no terminal, so this is the only
   trail if startup fails.
3. When frozen, `chdir(paths.data_dir())`. A Finder launch starts in `/`, which is
   read-only, and ProteoRift `mkdir`s `output_dir` relative to cwd when imported.
4. `QApplication`, theme, then the **single-instance `QLockFile`** at
   `<data>/app.lock` (`setStaleLockTime(0)`, `tryLock(100)`).
   - A second instance shows "Proteomics Assistant is already running. Switch to
     its window (check the Dock)." and exits.
   - A lock left by a crashed holder is still taken over, because QLockFile checks
     whether the recorded PID is alive.
5. `remove_stale_search_temp()` (§2), then `aboutToQuit → ollama_manager.stop_server`.
6. **StartWindow**: shows the project folder (browse button) and two buttons.
   - **Launch the App** checks the folder with `project_dir_problem`, `mkdir`s it,
     saves it, and opens SetupWindow.
   - **Delete the App** asks "Are you sure about this?" with Yes/No (No is the
     default), then runs the uninstaller in a `QThread` with a progress dialog.
     After that, logging is disabled so the deleted log folder is not recreated.
7. **SetupWindow** (`SetupWorker`, in this order):
   1. `ensure_server_running`: **fatal** on failure.
   2. Model check/pull, `qwen3:14b` (~9 GB): **fatal** on failure.
   3. `crux_manager.ensure_crux`: **not fatal**. FDR later reports itself
      unavailable.
   4. `proteorift_runner.ensure_proteorift_weights`: **not fatal**.

   A fatal error shows a plain-language message (from
   `ollama_manager.describe_failure` when it applies) with the log path, and a
   **Retry** button.
8. **MainWindow**. The launcher passes it `release_instance_lock` and `app_log`,
   because quitting during a search ends with `os._exit` (§10, item 1). Then
   `offer_restore(window)` shows the "Resume a past result?" dialog when past runs
   exist (`run_history.list_recent_runs`: up to `MAX_RUNS = 40`, newest first,
   each labelled "with FDR" or "FDR unavailable").

`python3 main.py` also works for development. It skips StartWindow, SetupWindow and
the lock, and needs an Ollama already running on 11434.

## 4. Uninstaller (`uninstaller.py`)

`planned_removals()` computes everything to delete **before** deleting anything,
because the `paths.*()` functions recreate folders when called.

**Removed:**
- data folder (workspace with all runs and analyses, Crux, the private Ollama and
  its models, `settings.ini`, `analysis_target.json`, the lock file)
- cache folder (temp, sandbox scratch, the HF fallback downloads)
- logs folder
- the four `legacy_paths()`, skipping any that equal or contain the project folder
- `qwen3:14b` from the **user's own** Ollama, but only if the app pulled it there
  (the settings flag). If the user's Ollama is not running, a temporary
  `ollama serve` is started just for the delete.
- the `.app` itself, moved to the Trash with `QFile.moveToTrash` (frozen only)

It first stops the server this process started and any leftover private server
(via `serve.pid`, killed only if `ps` shows the process is `ollama`).

**Kept:**
- the project folder
- the user's own Ollama install, its other models and `~/.ollama`
- `~/.cache/huggingface`
- the engines' leftovers in the system `$TMPDIR` (§2)

Any problems along the way are collected and shown together at the end.

## 5. Ollama (`ollama_manager.py`)

`ensure_server_running()`:
1. If a server answers on `127.0.0.1:11434` (`/api/version`) and is **≥ 0.9.0**
   (`MIN_OLLAMA_VERSION`), it is used as is. qwen3 needs 0.6.6+, and the `think`
   parameter sent on every call needs 0.9.0+.
2. If nothing is running but a binary is installed (`ollama` on PATH, or
   `/Applications/Ollama.app/...`) and `--version` is ≥ 0.9.0, the user's own
   binary is started with their environment minus `OLLAMA_HOST`.
3. Otherwise the app uses its **private Ollama**:
   - Version `0.34.4`, `ollama-darwin.tgz` from the GitHub release.
   - Checked against `PRIVATE_OLLAMA_SHA256 = e9c8fdda…22799` with
     `verified_download`.
   - Extracted with `tarfile` `filter="data"` into a staging folder, which is then
     renamed to `<data>/ollama/bin`, with a `.verified` marker.
   - Runs with `OLLAMA_HOST=127.0.0.1:11435`, `OLLAMA_MODELS=<data>/ollama/models`
     and `HOME=<data>/ollama/home`. Every other `OLLAMA_*` variable is dropped.
   - A private server still running from an unclean exit is reused.

Other behaviour:
- **Startup wait:** up to 30 s. If the process exits early, the error points to
  `ollama_serve.log`.
- **`stop_server()`** stops only a server this process started. The user's
  already-running Ollama is never stopped.
- **`pull_model_with_progress()`** sets the `pulled_model_into_user_ollama` flag
  when pulling into the user's Ollama, so the uninstaller removes only a model the
  app added.
- **`models_in_gpu()`** asks `/api/ps` on both 11434 and 11435 which models hold
  VRAM (used by the search runners, §7).
- **`describe_failure()`** turns llama-server crashes and connection errors into a
  plain message with the log path and a recent macOS crash report, if one exists.

The private binary is downloaded at first run; none is bundled in the `.app`.
(`requirements.txt:18` still says "bundled binary in resources/ollama_bin/", which
is stale.)

## 6. Bundled assets, downloads, Crux

### `bundled_assets.py` and `prepare_bundle_assets.py`

`ASSETS` lists 5 HuggingFace files. Each has a pinned revision and a SHA-256:
- ProteoRift weights `pytorch_model.bin`
- SpeCollate weights `specollate_model_weights.pt`
- the sample FASTA
- two sample MGFs

They live under `resources/{models,sample_data}`. That is `desktop_app/resources/`
in dev, and `sys._MEIPASS` (inside the `.app`) when frozen. They are read in place.
If one is missing (dev only), the engines download it into `<cache>/huggingface`,
never `~/.cache`.

`prepare_bundle_assets.py` must be run before a build. For each asset it:
1. keeps a destination file whose SHA already matches;
2. otherwise takes the file from an existing HF cache (`~/.cache/proteorift`,
   `~/.cache/huggingface/hub`) or downloads it with `hf_hub_download` at the
   pinned revision;
3. checks the SHA and **exits on a mismatch**.

`huggingface_hub` is not in `pyproject.toml` or `requirements.txt`. It comes in
as a dependency of the engines.

### `verified_download.py`

- `download(url, dest, expected_sha256, progress=None)` writes straight to `dest`,
  hashing in 1 MiB chunks (60 s urlopen timeout). On a mismatch it **deletes
  `dest`** and raises `ChecksumMismatch` (with `.actual`). Each caller words its
  own error message.
- `is_verified` / `mark_verified` handle `.verified` marker files, which hold the
  archive's SHA. An install is trusted only if its marker names exactly the
  expected archive.
- Used by `crux_manager`, `ollama_manager`, and (`sha256_file` only)
  `prepare_bundle_assets.py`.

### Crux (`crux_manager.py`)

- **Build:** Crux **4.3.2, x86_64** (`crux-4.3.2.Darwin.x86_64.zip` from GitHub),
  `ARCHIVE_SHA256 = 13ce5a93…03dc1`, run under Rosetta through a launcher script
  `<data>/crux/bin/crux` containing `exec arch -x86_64 "<binary>" "$@"`. The arm64
  build segfaults in Percolator; this is deliberate.
- **Lookup order:** `CRUX_BIN` env var, then the app's own install (only with a
  matching `.verified` marker), then `crux` on PATH. If none passes `_runs`
  (`crux percolator` with a 30 s timeout, output must contain "USAGE"), Crux is
  installed.
- **Install:** a Rosetta check, a verified download, then **`_safe_extract`**,
  which rejects any zip entry that escapes the install folder (absolute paths,
  `..`) and any symlink entry. Then the launcher is written, `_runs` is checked,
  and the marker is written.
- **Session cache:** `_confirmed_path` remembers, for this process, the crux path
  that last passed. Before this, every FDR run started crux under Rosetta just to
  check it. Only success is cached. `forget_confirmed()` is called by
  `percolator_runner` when launching crux fails or crux exits non-zero, so the
  next run checks again.

## 7. Searches (`search_common.py`, `*_runner.py`, `percolator_runner.py`)

Both runners share the same contract through `search_common.py`:

- **`pick_device()`**: `mps`, then `cuda`, then `cpu`.
- **`_stage_single_file()`**: both engines glob a folder, so each picked file gets
  its own `specollate_stage_*` folder in `<cache>/tmp`. That folder holds **one
  symlink** to `source.resolve()`, named like the picked file. It is a link, not a
  copy, because MGFs can be several GB. Neither engine writes into these folders.
  They are removed in `finally`, and at the next startup if the app quit mid-search.
- **`_run_with_mps_fallback(device, invoke)`** moves to CPU when MPS cannot be
  trusted. The reason goes into `result["note"]`.
  - Before an MPS run, if `ollama_manager.models_in_gpu(wait_seconds=3)` reports
    any model holding VRAM, the search runs on CPU directly. With another model
    loaded, MPS gave different scores on every run, with no error.
  - On an MPS capacity error ("invalid buffer size", "mps backend out of memory",
    "total allocated memory").
  - On ProteoRift's "expected a non-empty list of tensors": every MPS batch came
    back empty; the same data on CPU found PSMs.
  - When Metal printed a GPU out-of-memory message during the run
    (`output_capture.mps_oom_seen`).
- **`empty_result()`**: the result for failures before a run folder exists, with
  `output_dir: ""`.
- **`build_result()`**:
  - runs Percolator when both PINs exist and writes `fdr_summary.json`, even when
    FDR failed;
  - lists `generated_files`;
  - for a failed run (`error is not None`) that wrote **no files at all**, deletes
    the run folder and sets `output_dir = ""`. Partial results are kept for
    diagnosis.
  - Always clears `current_run_dir`.
- **`current_run_dir` / `discard_run_dir()`**: used on quit during a search
  (§10, item 1). Only a folder inside the workspace is deleted.

Result dict: `success, device, execution_time (MM:SS), output_dir, generated_files,
sample_data_used, error?, note?, fdr_analysis?, search_params`.

**SpeCollate**:
- `DEFAULT_SEARCH_PARAMS = 7 ppm, charge 5`; the card shows tolerance (0.1–100 ppm)
  and max charge (1–5).
- `_reset_specollate_config()` runs before every search, because SpeCollate caches
  its parsed `.ini` per process (without the reset, a 20 ppm search reused an
  earlier 7 ppm).
- `specollate_patch.apply()` installs its memory fixes before each search.

**ProteoRift**:
- `DEFAULT_SEARCH_PARAMS = 10 ppm, charge 3`; the card shows **tolerance only**.
- ProteoRift's `charge` does not filter spectra. It only sets how many
  `charge-1..N` columns the `.pin` gets; the real filter is ProteoRift's own fixed
  `[input] charge: 5`. Charge stays 3 and is recorded in `search_params`.
- The weights are set directly on the searcher (`searcher.model_paths`), so it does
  not re-download.
- An `import proteorift` failure becomes a clean error result.

**Percolator** (`percolator_runner.py`):
- Runs `crux percolator` with `Popen` and echoes its output into the live log.
- The process handle is kept in `_running_process` so `kill_running_crux()`
  (terminate, kill after 2 s) can stop it on quit.
- Parses the PSM files by column name and computes `fdr_table` at
  `FDR_LEVELS = (0.01, 0.05, 0.10)`, unique peptides/proteins, top proteins and
  score distributions.
- Every failure returns `{"available": False, "error": ...}` instead of raising.

Live output (tqdm, crux) is captured at the file-descriptor level by
`output_capture.run_captured()` and shown in `widgets.OutputLogCard`.

**Note on PIN `ScanNr`:** in both engines it is an internal index, not the real
scan number. SpeCollate uses a line counter (`preprocess.py:159`) and ProteoRift
uses `scan_id = i` (`read_spectra.py:388`). The app does not use it as a scan
number anywhere.

## 8. Code sandbox (`code_sandbox.py`)

`run_code(code, run_dir, timeout=30, read_paths=None)`. Its checks, in order:
1. `code` must be a string.
2. `run_dir` must exist and be **inside the workspace**.
3. `/usr/bin/sandbox-exec` must exist. **If it is missing, the code is not run**:
   it fails closed with "the macOS sandbox (sandbox-exec) is not available, so
   generated code is not run".
4. Markdown fences are stripped.
5. Static check (`ast.walk`):
   - Imports must be in `ALLOWED_IMPORTS` (pandas, numpy, json, math, statistics,
     re, collections, itertools, ast, datetime, functools, heapq, bisect, decimal,
     fractions, textwrap, string, random, matplotlib).
   - `__import__`/`eval`/`exec`/`compile` are rejected, but **only as bare names**:
     `builtins.eval(...)` is not caught by this check.
   - A syntax error is retried once through `_autofix_bare_escapes`.

The code is wrapped in a runner template. The template first sets **rlimits inside
the child**: `RLIMIT_NOFILE 256`, `RLIMIT_FSIZE 2 GiB`, `RLIMIT_CPU timeout+5 s`.
If setting a limit fails, it is silently skipped. Uncaught exceptions are printed
as `SANDBOX_ERROR` + traceback. The command is:

```
/usr/bin/sandbox-exec -p <profile> <interpreter>
  dev:    sys.executable -I <script>
  frozen: sys.executable --run-sandbox-script <script>   (§3 step 1)
```

with `cwd=run_dir` and `timeout=30` (`DEFAULT_TIMEOUT_SECONDS`; it was raised from
20 s for matplotlib's font cache on first import).

**Profile** (`_sandbox_profile`, lines 355–377):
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
- Runtime paths are `sys.prefix`, `sys.base_prefix`, `sys.exec_prefix`, the
  interpreter's folder and site-packages, plus `_MEIPASS` and the `.app` when
  frozen. Every path is added both as given and `realpath`ed.
- Because the base is `(allow default)`, everything not denied stays allowed. For
  example, `/etc`, `/System`, `/usr` and `/Library` are readable, and file
  metadata (names, sizes) is readable everywhere.

**Environment** (`_sandbox_env`): nothing is inherited from the app.
- `PATH=/usr/bin:/bin`
- `HOME`, `TMPDIR`, `MPLCONFIGDIR` under `<cache>/sandbox` (the matplotlib cache is
  kept between runs)
- `LANG`/`LC_ALL=en_US.UTF-8`
- `MPLBACKEND=Agg`: load-bearing; without it `plt.show()` hangs forever
- `PYTHONNOUSERSITE=1`, `PYTHONDONTWRITEBYTECODE=1`

**`working_dir_for(source_dir, source_file=None)`**:
- A folder inside the workspace is used as is.
- For a folder outside it, a mirror folder is created at
  `<workspace>/analyses/<name[:60]>-<sha1[:10]>`. It holds symlinks to the
  source's top-level entries (or to the one picked file), and the source is passed
  as a `read_path`.
- Relative paths still work; the user's files are readable but not writable; and
  everything the code writes stays in the workspace.
- The same source always gets the same mirror, so earlier output is still there.
- For a raw `.mgf` the working folder is a `spectra_graphs/<ts>` folder instead,
  and the `.mgf` itself is the `read_path`.

**After the run:**
- `files_written` is computed from an mtime diff, so a same-name overwrite counts.
- An `ok` run with empty stdout gets a warning note.
- More than `MAX_IMAGES_PER_CALL = 20` images makes the call fail.
- stdout is capped at 8000 characters.

**Threat model, stated honestly.** The sandbox is meant for a model that makes
mistakes but cooperates, not for an attacker.
- The AST check is a guard rail, not a boundary.
- The Seatbelt profile does block network, process creation, reads of user and
  temp folders, and writes outside the work and scratch folders, but it starts
  from `(allow default)`.
- rlimit failures are ignored.
- **Apple has deprecated `sandbox-exec`** (`man sandbox-exec`: "The sandbox-exec
  command is DEPRECATED"). It still ships and works on current macOS, but it could
  disappear. If it does, the app stops running generated code (fail closed); it
  does not run it unsandboxed.

`claim_guard.py` (regex only, no LLM) checks the model's final text against the
files that were actually written this turn. If the text claims a file, table or
image that was never produced, `ToolChatWorker` asks for one correction. If that
fails too, the reply is replaced by a fixed statement of the real files.

## 9. Chat, routing, analysis (`router.py`, `ollama_client.py`, `workers.py`, `main.py`)

- **Router:** `classify_search_intent()` sends the last `HISTORY_WINDOW = 6`
  messages plus the new one with `ROUTER_SYSTEM_PROMPT` through `chat_once`.
  - It is capped at `ROUTER_NUM_PREDICT = 8` tokens, so a rambling reply cannot
    hold Ollama's single slot.
  - `_parse_intent` falls back to `chat` for anything unclear.
- **Engine requests** open an `UploadCard`. Asking for the other engine while a
  card waits for files greys out the old card and opens a new one. Only one search
  runs at a time (`pending_engine` / `running_engine`).
- **Chat without results:** `StreamChatWorker` streams `CHAT_SYSTEM_PROMPT`
  replies.
- **Chat with a results folder or a picked file:** `ToolChatWorker`.
  - Up to `MAX_TOOL_ROUNDS = 3` rounds of `chat_with_tools` → `run_code`, then a
    forced tools-off `chat_once` if tools were used.
  - Each run is shown as an `AnalysisCard` (code, stdout/error, CSV table, images).
  - `history_additions` gives the model memory of its own earlier code across
    turns.
  - For a raw `.mgf`, `require_explicit_selection` refuses any tool call until a
    user message names a scan number or TITLE.
- **Analysis target:** a picked folder or file is saved in
  `<data>/analysis_target.json` and checked on load (ignored if the path is gone).
  A new completed search clears it. After Stop, the target stays active.
- **All three model calls are streamed internally** (`ollama_client._collect_stream`,
  lines 382–397), so Stop can abort them; see item 8.

## 10. Changes in session 2026-11-05 (items 1–8)

1. **Quitting during a search** (`main.closeEvent` / `_quit_during_search`,
   `main.py:528–567`).
   - The dialog says the search will be stopped and its unfinished results deleted.
   - On Yes, in this order: read `current_run_dir`, `kill_running_crux()`,
     `discard_run_dir()`, `stop_server()`, release the lock, log, `os._exit(0)`.
   - `os._exit` is needed because PyTorch work cannot be cancelled, and Qt aborts
     the process if a running QThread is destroyed on a normal exit.
   - Known leftovers: the engines' files in the system `$TMPDIR` (§2).
2. **Staging by symlink** instead of copying (§7), plus cleanup of stale staging
   folders at startup, after the lock is acquired (§2).
3. **Project folder rule** (`paths.project_dir_problem`, §2).
4. **ProteoRift card shows tolerance only**, with a 10 ppm default; charge is fixed
   at 3 (§7). `UploadCard(tolerance_default=…, show_charge=False)`.
5. **Failed run without files leaves no folder**, and `output_dir = ""` (§7,
   `search_common.py:222–227`).
6. **Crux session cache** (`_confirmed_path` / `forget_confirmed`, §6).
7. **MGF scan numbers** (`main.py:85–130`): `_block_scan_number` is used by "pick N
   random spectra".
   - Order: `SCANS=` (a range uses its first number), then a strict TPP title
     `<run>.<scan>.<scan>.<charge>` (both numbers must be equal), then `scan=<n>`
     in the title; otherwise the block is skipped.
   - Results are cached by `lru_cache(4)` keyed on path + `st_mtime_ns` + size, so
     a file rewritten in place is read again.
   - The `MGF_ADDENDUM` example `scan_number(spec)` uses the same rules in the same
     order, so the scans the app picks are the ones the model's code finds.
   - Still open: the descriptive text at the top of `MGF_ADDENDUM` mentions only
     the TPP title format (left unchanged).
8. **Stop now really stops the model.**
   - **Cause:** `chat_with_tools` and `chat_once` used to be non-streamed calls.
     After Stop, the cancelled reply kept generating, and with
     `OLLAMA_NUM_PARALLEL=1` the next request queued behind it. Measured: about
     109 s of waiting after Stop while the model was mid-reply.
   - **Fix:**
     - Both functions now stream internally through `_collect_stream`, which
       closes the stream (dropping the HTTP connection) once `should_stop()` is
       true.
     - `ToolChatWorker` passes `should_stop`, and `CallableWorker(pass_should_stop=True)`
       passes it to the router.
     - The router reply is capped at 8 tokens.
   - **After the fix:** about 1 s after Stop in the measured cases.
   - **Still open:**
     - Stop before the first token still waits for prompt processing (prefill).
     - Sandbox code that is already running is not killed; it finishes or hits its
       30 s timeout.

## 11. Packaging (`ProteomicsAssistant.spec`)

- **Onedir:** `EXE(exclude_binaries=True)` + `COLLECT` + `BUNDLE`. Files sit
  unpacked inside the `.app`, so there is no extraction to a temp folder on each
  launch or each sandbox call.
- `upx=False`.
- Entry point `python_codes/app_launcher.py` (`pathex=['python_codes']`).
- `collect_all` for specollate, torch, huggingface_hub, ollama, proteorift and
  matplotlib.
- Excludes PyQt5, PySide2, PySide6 and nltk.
- Data: `resources/models → models`, `resources/sample_data → sample_data`. Run
  `prepare_bundle_assets.py` first.
- No Ollama binary is bundled.
- `bundle_identifier = edu.fiu.pcdslab.proteomicsassistant`, version 1.0.0,
  `LSMinimumSystemVersion 12.0`.
- The `.app` has not been rebuilt with the current code. The build must only be run
  on the user's explicit request.

`pyproject.toml`: `requires-python >=3.10`, dependency ranges, an optional `build`
extra (pyinstaller), the script `proteomics-assistant = app_launcher:main`, and the
25 flat `py-modules`. `requirements.txt` pins the exact tested versions
(Python 3.12).

## 12. Open / deferred

- A persistent background worker instead of one subprocess per sandbox call:
  deferred, ask first.
- Chat history length versus `NUM_CTX`: not addressed.
- Old runs under `~/Downloads/...` are not migrated (only deleted by the
  uninstaller).
- `requirements.txt:18` (bundled `ollama_bin`) is stale, and `huggingface_hub` is
  not listed as a dependency.
- Stop limitations (item 8), and `sandbox-exec`'s deprecation (§8).
