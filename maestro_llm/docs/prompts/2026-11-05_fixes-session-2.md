# Task: a set of fixes and small features in desktop_app (Proteomics Assistant)

Read AGENTS.md and follow it. These rules matter most here:
- No `git add/commit/push`. At the end, give me commands I can copy.
- Do not use `git stash` / `checkout` / `reset`: the working tree has large uncommitted
  changes that are my work.
- Do not run PyInstaller and do not build the .app.
- Work from `desktop_app/python_codes/`. After every edit, run `python3 -m py_compile <file>.py`.
- Reproduce bugs by running the code. Don't guess.
- Do only what is listed below. Do not touch the prompt text in `ollama_client.py`.
- Never touch my real settings: no writes to my real `settings.ini` and no changes to my
  project folder (`~/Documents/ProteomicsAssistant`). In test processes, override
  `paths.project_dir` or point settings at a temp file. For any temp files, use the temp
  directory from the environment.
- Out of scope for this session: chat history growth / NUM_CTX, a persistent background
  worker, migrating legacy runs out of ~/Downloads, and the `legacy_paths()` list. That
  list includes ~/.cache/proteorift, and deleting it on "Delete the App" is the intended
  behavior.

For every item: (1) reproduce or confirm the problem by running the code, (2) make the
smallest fix, (3) confirm by running that it is fixed, (4) confirm that nearby behavior
still works (each item says what to check). If a fix could cause a new bug, or an item
turns out to be different from how it is described here, stop and ask me.

Order: do items 0–8 in the order below. Stop after items 3 and 6, report, and wait for my
"ok" before going on. Item 9 (docs) comes last, because it has to describe the result.

---

## Background: the current code (checked by reading, Nov 5)
- `search_common.py` holds `_stage_single_file`, `check_extensions`, `empty_result`,
  `_run_with_mps_fallback`, `build_result` and `pick_device`. `specollate_runner.py` and
  `proteorift_runner.py` both use them.
- Every search runs in a `workers.CallableWorker` (a `QThread`) in the same process, started
  in `MainWindow._launch_search` (`main.py`, around line 796, as `self._search_thread`).
  Before the search, the model is unloaded (`before=unload_model`).
- FDR: `search_common.build_result` → `percolator_runner.run_percolator`, which calls
  `crux_manager.ensure_crux()` and then starts crux with `subprocess.Popen` (a local
  variable, so nothing outside can reach it).
- `app_launcher.main()` connects `app.aboutToQuit` to `ollama_manager.stop_server` (which
  only stops a server this process started, i.e. the private one on 11435), holds a
  `QLockFile`, and calls `sys.exit(app.exec())`.
- `paths.new_run_dir(engine)` creates `<workspace>/<engine>/runs/<timestamp>` right away,
  before the search starts.

---

## 0. pyproject.toml: add the two missing modules
`[tool.setuptools] py-modules` already lists `paths`, `bundled_assets`, `start_window` and
`uninstaller`, but is missing `search_common` and `verified_download`. Other modules import
both, so `pip install .` gives an app that fails at startup with `ModuleNotFoundError`.
Add them in alphabetical order. Then compare the list against every `python_codes/*.py`:
every .py file must be listed, and nothing else.
Check: run `pip wheel . --no-deps -w <tmp>` from `desktop_app/`, then `unzip -l` the wheel
and confirm every module is in it. Do not install anything into my environment.

## 1. Closing the window during a search: confirm, then exit cleanly and hard
### The problem
`MainWindow.closeEvent` (`main.py`, around line 477) asks "Are you sure ... Any search in
progress will be stopped." On Yes it accepts, but nothing actually stops the search:
- The search `QThread` keeps running while the event loop ends and `app_launcher.main()`
  calls `sys.exit`. Destroying a running `QThread` can abort the process with
  "QThread: Destroyed while thread is still running" (a crash report instead of a normal
  exit).
- If the search is in the FDR step, the crux child process (`subprocess.Popen` in
  `percolator_runner.run_percolator`) can outlive the app.
- The half-written `runs/<timestamp>` folder stays in the workspace and may later show up
  in "Past results…" as if it were a real run.
- The message promises the search "will be stopped", which is not what happens.
None of this has been reproduced yet. Reproduce it first: start a sample search
(SpeCollate, and separately ProteoRift), close the window during the engine phase and
during the FDR phase, and record what `app.log` shows, whether macOS reports a crash,
whether a `crux` process is still alive (`pgrep -fl crux`), and what is left in the run
folder.

### Wanted (my decision)
When a search is running (`self._search_thread` is alive), closing the window (red button
or Cmd+Q) must:
1. Ask Yes/No with honest wording, e.g. "A search is running. Quit anyway? The search will
   be stopped and its unfinished results deleted." Default button: No. On No, call
   `event.ignore()` and change nothing.
2. On Yes, do all of this, in this order, and then exit with `os._exit(0)` (PyTorch work
   in the thread cannot be cancelled cleanly, so we don't try):
   - Kill the crux child process if one is running. `percolator_runner` must keep a handle
     to the running `Popen` (for example a module-level variable that is set while crux runs
     and cleared afterwards) so it can be killed from the UI thread. `terminate()`, a short
     `wait`, then `kill()`. Crux is started through the `arch -x86_64` wrapper script, so
     check that killing the handle really stops the `crux` process and does not leave the
     Rosetta child behind. If it does, start it in its own process group
     (`start_new_session=True`) and kill the group.
   - Delete the unfinished run folder. The UI currently doesn't know its path
     (`new_run_dir` is called inside the runner), so the runner has to expose it (for
     example a module-level "current run dir" in `search_common`/`paths`, set when the run
     dir is created and cleared when the result is built). Delete only that one folder, and
     only if it is inside `paths.workspace_dir()`.
   - Run the cleanup that `aboutToQuit` would normally run, because `os._exit` skips it:
     `ollama_manager.stop_server()` (so a private Ollama on 11435 isn't left running), and
     release the `QLockFile` (it is local to `app_launcher.main()`; find a clean way to
     reach it, without changing how the lock is acquired).
   - Write one line to `app.log` saying the app quit during a search.
   The staging folders in `temp_dir()` are not cleaned here (their `finally` won't run).
   The startup cleanup from item 2c handles them.
3. With no search running, keep the current confirmation exactly as it is.

### Check
- Close during the engine phase and during the FDR phase, both engines, Yes: the process
  exits with no crash report, no `crux` process remains, the run folder is gone, no private
  Ollama remains (if one was used), and the next launch does not say "already running".
- The same with No: the search continues and finishes normally, and its results card
  appears.
- Closing after the search has finished, and closing with no search ever started: behave
  exactly as before.
- Closing during an LLM reply (no search): behaves as before. Describe what happens.
- Confirm by running the app, not from documentation, that Cmd+Q goes through
  `closeEvent`. If it doesn't, tell me before working around it.
- "Past results…" (`run_history`) does not list the deleted run.

## 2. _stage_single_file: symlink instead of a copy, plus cleanup after a crash
`search_common._stage_single_file` (line 37) creates `specollate_stage_*` in
`paths.temp_dir()` and copies the whole input .mgf/.fasta into it (`shutil.copy2`). The
engines take a folder and read every `*.mgf` / `*.fasta` in it, which is why the single
file is staged in its own folder. That idea stays. Only the copy goes away: .mgf files can
be several GB, and every search currently spends time and disk space on a second copy.
a) Replace the copy with a symlink in the same staging folder. If either engine does not
   work through a symlink, change nothing and tell me. Do NOT fall back to a hardlink or a
   copy (my decision).
   You MUST confirm that neither SpeCollate nor ProteoRift writes anything into `mgf_dir` /
   `peptide_db` or opens the input file for writing: through a symlink, that would damage
   my original file. Compare the sha256 and mtime of the source files before and after the
   search, and list what is in the staging folder after the search (before the `finally`
   deletes it, for example with a temporary debug hook that you remove afterwards).
   Check: run a real search with both engines on files that are NOT in the bundled sample
   data. Copy the sample .mgf/.fasta into a separate temp folder and call `run_specollate`
   and `run_proteorift` on those copies, before and after the change. The results (PSM
   counts, fdr_summary) must match.
b) `mgf_stage` / `peptide_stage` (`fasta_stage` in ProteoRift) are created before the
   `try` (`specollate_runner.py` line 93 vs `try` at 107; `proteorift_runner.py` line 80 vs
   89). If staging the second file fails, the first staging folder is left behind. Move both
   inside the try/finally in both runners, and make the `finally` cope with a folder that
   was never created.
c) Cleanup at startup: delete leftover `specollate_stage_*` and `specollate_patch_*`
   folders in `paths.temp_dir()` (`specollate_patch_*` is made at `specollate_runner.py`
   lines 95 and 128). Do it AFTER the `QLockFile` is acquired in `app_launcher.main()`, not
   earlier, so you never delete files that a running instance is using. Don't delete
   anything else in `temp_dir()`: `crux.zip` and `ollama-darwin.tgz` live there while they
   download. `shutil.rmtree` on a folder containing a symlink removes the link, not its
   target. Confirm this by running it on a test folder.
   Check: create a fake `specollate_stage_xxx` with a symlink to a test file, run the
   cleanup, and confirm the folder is gone and the target file is intact. Also confirm that
   a `crux.zip` placed in `temp_dir()` is left alone.

## 3. Block a project folder inside the app's own folders
The project folder is where "Save to project folder" copies results, and "Delete the App"
never deletes it. Today nothing checks the chosen path:
- `StartWindow._choose_folder` / `_launch` (`start_window.py`, lines 82–97) save whatever
  is in the text field.
- `MainWindow._on_change_project_folder` (`main.py`, around line 684) saves whatever the
  dialog returns.
So the user can pick a folder inside `paths.data_dir()` (including the workspace),
`cache_dir()` or `logs_dir()`. Already confirmed by running the code:
- If project == workspace, `paths.export_to_project` fails with `SameFileError`, and the user
  sees "Could not save: …".
- If the project is inside the workspace, saving just duplicates results inside the app's
  own folder, which "Delete the App" is supposed to remove.
- If the project is inside data_dir, `uninstaller.planned_removals()` (which never deletes a
  folder that contains the project folder) skips the WHOLE data_dir. Crux, the private
  Ollama with its model, all runs and settings.ini stay on disk, yet the user is told
  "Proteomics Assistant was deleted from this Mac".
Wanted: one shared validator in `paths.py` that rejects a path that equals any of these
three folders or is inside one of them. Compare with `resolve()`, and handle symlinks and
macOS's case-insensitive file system. Call it in `StartWindow._choose_folder`, in
`StartWindow._launch` (in case a bad value is already saved in settings.ini, or was typed
into the field), and in `MainWindow._on_change_project_folder`. Show a clear message and
don't save the value.
Do NOT reject a path that CONTAINS the app's folders (such as `~` or `~/Library`). The
`planned_removals()` guard is still needed for that case. Check that the uninstaller then
removes the app's folders and leaves the project folder alone. Don't change
`planned_removals()` unless that check fails.
Check: run the validator on the workspace, a subfolder of the workspace, data_dir,
cache_dir/tmp, logs_dir, ~/Documents/ProteomicsAssistant, ~, ~/Library, and a symlink that
points at the workspace. Confirm that `export_to_project` and `planned_removals` still work
as before for allowed paths. The default project folder must still be accepted.

**Stop here and report. Wait for my "ok".**

## 4. ProteoRift search parameters in the UI
Today `proteorift_runner._make_searcher` hardcodes `precursor_tolerance=10`,
`precursor_tolerance_type="ppm"`, `charge=3`. The upload card shows no settings for
ProteoRift (`main.py` around line 403: `show_params=engine == "specollate"`), and the
result dict has no `search_params` for ProteoRift (SpeCollate sets
`result["search_params"]`).
Wanted (my decisions):
- Expose only **precursor tolerance (ppm)** and **max charge**. Keep `length_filter=True`
  and the other ProteoRift filters at their current values, not in the UI.
- Defaults stay as today: **10 ppm and charge 3**, so a search with untouched settings
  behaves exactly as now. The library's own defaults (7 ppm, charge 4) are NOT used.
- Mirror the SpeCollate design: a `DEFAULT_SEARCH_PARAMS` in `proteorift_runner.py`;
  `run_proteorift(mgf_path, fasta_path, search_params=None)` and
  `run_proteorift_sample(search_params=None)` merge them like SpeCollate does; and the
  result gets `result["search_params"]` in the same shape as SpeCollate's.
- `UploadCard` currently has SpeCollate-specific bits: `TOLERANCE_RANGE` default 7.0, the
  charge range 1–5 with the comment "SpeCollate caps charge at 5 internally", and a default
  charge of 5. Make the defaults and ranges per engine, without changing anything for
  SpeCollate. Find ProteoRift's valid charge range in the installed `proteorift` package's
  code (how `charge` is used), not by guessing, and tell me what you found and where.
- Wire it through `main.py`: `_on_run_requested`, `_start_search` and `_on_sample_requested`
  currently pass `search_params` only to SpeCollate.
- Check whether ProteoRift caches its config per process, the way SpeCollate does (see
  `_reset_specollate_config`: a second search reused the first search's tolerance). Run two
  ProteoRift searches in one process with different tolerances and confirm the second one
  really used its own value (from ProteoRift's log or its output, not from our dict).
- Check that the explanation the model gives after the search, and the restore of a past
  run, still work with the new `search_params` key. Do not change any prompt text. If the
  explanation would need a prompt change to mention the parameters, tell me instead.
Check: sample search with defaults matches a run made before the change (PSM count,
fdr_summary). A search at, for example, 20 ppm / charge 2 gives a different result and
records those values. SpeCollate's card, defaults and results are unchanged.

## 5. Delete empty runs/<timestamp> folders after a failed search
`paths.new_run_dir()` creates the run folder before the search starts. When a search fails
before writing anything, an empty `runs/<timestamp>` stays behind.
Wanted (my decision): right after a FAILED search, delete its run folder only if it is
completely empty: no files at all, in any subfolder (a folder holding only empty
subfolders counts as empty). Never delete a folder that has any file in it: partial results
stay, for diagnosis. Successful runs are never touched. Don't add a cleanup of older empty
folders at startup.
- Do it in one place shared by both runners (`search_common`), not twice.
- Check what `empty_result` / `build_result` return as `output_dir` for a failed run
  (`empty_result` returns `output_dir=""` on purpose, since an earlier change). Make sure
  nothing in `main.py` or `widgets.py` later shows or opens a folder that has been deleted
  (results card, "Show in Finder", "Save to project folder").
- Make sure this does not conflict with item 1 (which deletes the run folder on quit).
Check: force a failure before the engine writes anything (for example a .mgf with no
spectra, or an extension mismatch, whichever happens after `new_run_dir`). Confirm the
folder is gone and the UI shows the error normally. Force a failure after some files were
written, if you can find a realistic way, and confirm that folder stays. A normal
successful sample search is unchanged, and `run_history.list_recent_runs()` still works.

## 6. ensure_crux: remember the check for the session
`crux_manager.ensure_crux()` calls `_runs(found)` every time. That starts
`crux percolator` (under Rosetta on Apple Silicon, with a 30 s timeout) just to see it
print "USAGE". It is called from the setup window and again before EVERY FDR run
(`percolator_runner.run_percolator`), so each search pays for an extra Rosetta start.
Wanted: once `ensure_crux()` has confirmed a binary works, remember that path for the rest
of the process and return it without running crux again. Rules:
- Cache only success. A failed check or a failed install is never cached.
- Cache the path that was checked. If `CRUX_BIN` or the found path changes, check again.
- If the cached path no longer exists on disk, check again.
- If running the cached binary later fails in `run_percolator`, the next call must check
  again (clear the cache on that failure). Keep the error messages the user sees the same.
- `install_crux()` keeps its own verification. After a successful install, the new path
  may be cached.
Measure it: time `ensure_crux()` on the first and the second call in one process, before
and after the change, and time a full sample search's FDR step before and after.
Check: setup window → search → second search all work. Delete or rename the crux install
during a session (on a test copy, or with `CRUX_BIN` pointing at a temp copy) and confirm
the next FDR rechecks and reports or reinstalls as before. Don't touch the Rosetta /
x86_64 choice.

**Stop here and report. Wait for my "ok".**

## 7. _mgf_scan_numbers: diagnose SCANS= support, then fix
`main._mgf_scan_numbers` (around line 82) is used by `_random_scan_note` for "pick N random
spectra" requests on an active .mgf: the app picks real scan numbers so the model can't
invent them. Today it reads only `TITLE=` lines and takes `split(".")[-2]`. That works for
the Trans-Proteomic-Pipeline style `TITLE=<file>.<scan>.<scan>.<charge>` (as in
`160829_S_HPFG_01_04_dil1_10.mgf` in the project root), but:
- it ignores `SCANS=` lines, which many MGF exporters write (MSConvert, MaxQuant, ...);
- titles like `TITLE=... scan=1234 ...` or `controllerType=0 ... scan=1234` give a wrong
  number or none;
- if a title has an unrelated number in that position, it returns a wrong scan number
  without any sign that it went wrong.
Diagnose first, by running the function:
1. Build small test .mgf files for each title/SCANS style: TPP style; `SCANS=` with a free-
   text title; MSConvert's `scan=` in the title; a `SCANS=` range like `1234-1236`; no scan
   information at all; and a mix inside one file. Show what the function returns for each.
2. Find out what the rest of the pipeline treats as "the scan number": what the sandbox
   plotting code the model writes uses to find a spectrum by scan, and what SpeCollate /
   ProteoRift / the PIN files use. The numbers we pick must be the numbers that code can
   then find. If those disagree, stop and tell me before fixing anything.
3. Report: why it fails, for which formats, and the exact fix you plan.
Then fix it: per spectrum (BEGIN IONS … END IONS), use `SCANS=` if present, otherwise the
scan from the title (TPP style, then `scan=<n>`), otherwise skip the spectrum. For a
`SCANS=` range, decide with me in the report. Don't change `_requested_count`, the random
picking, `MAX_RANDOM_SPECTRA` or the note text. Mind the `@lru_cache` on a path: if the file
changes on disk during a session, the cache returns stale scans. Tell me whether that
matters and don't change it without asking.
Check: every test file gives the expected list; the TPP-style file in the project root
gives the same list as before the change; and a "pick 3 random spectra" request on an
active .mgf still works end to end in the app.

## 8. Stop, then the next LLM request loads forever. DIAGNOSIS ONLY, no code changes
I see that after pressing Stop, the next request hangs as if Ollama were dead. I don't
remember in which situation I pressed Stop, and I didn't check whether waiting 1–3 minutes
after Stop helps.
Hypothesis (not confirmed): `chat_with_tools` and `chat_once` (used by the router and by
`ToolChatWorker`) are not streamed. Stop only sets the `cancelled` flag, so the HTTP request
keeps going. Ollama finishes generating the cancelled reply (up to 16k context on a 14B
model), and the new request waits in the queue behind it.
Check other possible causes too: `_cancelled_threads`, signals from a cancelled worker
(`_from_cancelled_worker`), the `busy` flag and button state, what `self.history` contains
after a cancel, and `pending_target_note`.
Reproduce all of these. Press Stop during:
(a) a plain chat reply (`StreamChatWorker`),
(b) a file analysis (`ToolChatWorker`), including in the middle of a sandbox call,
(c) the explanation of search results (sample data is fine),
(d) the router phase ("Thinking").
For each case, record: whether the next request gets an answer and how long it takes;
what Ollama shows meanwhile (`/api/ps`, the log
`~/Library/Logs/ProteomicsAssistant/ollama_serve.log`, or the user's own Ollama log);
and what appears in `app.log`.
Deliverable: a report with the confirmed cause and fix options, with the pros and risks
of each. Do not change any code for this item.

## 9. Documentation (last)
Write a new `reports/2026-11-05_project-documentation.md` in the ROOT `reports/` folder,
in English, following the structure of the previous
`reports/2026-10-17_project-documentation.md`. That file is partly out of date (line 30 still
says `qwen2.5:14b-instruct`, line 153 still says `~/Downloads/{specollate_test,proteorift_test}/runs`).
Don't edit it; the new file replaces it. It must cover:
- `paths.py` and the storage layout (the workspace, nothing in ~/Downloads any more,
  "Save to project folder", settings.ini) and the new project-folder rule from item 3;
- the StartWindow → SetupWindow → MainWindow startup order and the QLockFile;
- the uninstaller: what it removes and what it does not;
- the Ollama logic (the user's own Ollama if ≥ 0.9.0, otherwise a private 0.34.4 on port
  11435 with a SHA check);
- bundled_assets and prepare_bundle_assets.py;
- `search_common.py` and `verified_download.py`;
- the Crux SHA check, `_safe_extract`, and the session cache from item 6;
- sandbox-exec: what is allowed and denied, the `working_dir_for` mirrors, rlimits, the
  minimal env, and the threat model, without overstating it. Also note that Apple marks
  `sandbox-exec` as deprecated, and what the app does if it is missing;
- the onedir .spec, `THINK=False`, and the `qwen3:14b` model;
- both engines' search parameters (item 4), quitting during a search (item 1), staging
  (item 2), empty run folders (item 5), scan-number reading (item 7);
- the item 8 diagnosis as a known open bug.
Check every statement against the code as it is after this session. Afterwards, tell me
that the copy in `desktop_app/reports/` needs to be refreshed by hand. Also check
`.claude/CLAUDE.md` and AGENTS.md for anything this session made out of date or that
contradicts the code, and list it. Only edit them where the fix is obvious.

---

## At the end
- A summary for each item: what changed (file:lines), how it was checked, and what is
  still open.
- The `py_compile` result for every file.
- git commands for me to copy. Don't run them yourself.
