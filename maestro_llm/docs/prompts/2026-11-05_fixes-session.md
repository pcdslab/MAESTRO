# Task: a set of fixes in desktop_app (Proteomics Assistant)

Read AGENTS.md and follow it. These rules matter most here:
- No `git add/commit/push`. At the end, give me commands I can copy.
- Do not run PyInstaller and do not build the .app.
- After every edit, run `python3 -m py_compile <file>.py` (from `desktop_app/python_codes/`).
- Reproduce bugs by running the code. Don't guess.
- Do only what is listed below. Do not touch the prompt text in `ollama_client.py`.
- Out of scope for this session: chat history growth / NUM_CTX, a persistent background
  worker, migrating legacy runs out of ~/Downloads, and the `legacy_paths()` list. That
  list includes ~/.cache/proteorift, and deleting it on "Delete the App" is the intended
  behavior.

For every item: (1) reproduce or confirm the problem by running the code, (2) make the
smallest fix, (3) confirm by running that it is fixed, (4) confirm that nearby behavior
still works (each item says what to check). If a fix could cause a new bug, or an item
turns out to be different from how it is described here, stop and ask me.

---

## 1. pyproject.toml: add the new modules
`[tool.setuptools] py-modules` is missing `paths`, `bundled_assets`, `start_window` and
`uninstaller`. Add them in alphabetical order. Then compare the list against every
`python_codes/*.py`: every .py file must be listed, and nothing else.
Check: run `pip wheel . --no-deps -w <tmp>` from `desktop_app/` (use the temp directory
from the environment for `<tmp>`), then `unzip -l` the wheel and confirm every module is
in it. Do not install anything into the user's environment.

## 2. Stop, then the next LLM request loads forever. DIAGNOSIS ONLY, no code changes
The user reports that after pressing Stop, the next request hangs as if Ollama were dead.
They don't remember in which situation they pressed Stop, and they didn't check whether
waiting 1–3 minutes after Stop helps.
Hypothesis (not confirmed): `chat_with_tools` and `chat_once` (used by the router and by
ToolChatWorker) are not streamed. Stop only sets the `cancelled` flag, so the HTTP request
keeps going. Ollama finishes generating the cancelled reply (up to 16k context on a 14B
model), and the new request waits in the queue behind it.
Check other possible causes too: `_cancelled_threads`, signals from a cancelled worker,
the `busy` flag and button state, the contents of `self.history` after a cancel, and
`pending_target_note`.
Reproduce all three cases. Press Stop during:
(a) a plain chat reply (StreamChatWorker),
(b) a file analysis (ToolChatWorker), including in the middle of a sandbox call,
(c) the explanation of search results (sample data is fine).
Also press Stop during the router phase ("Thinking").
For each case, record: whether the next request gets an answer and how long it takes;
what Ollama shows meanwhile (`/api/ps`, the log
`~/Library/Logs/ProteomicsAssistant/ollama_serve.log`, or the user's own Ollama log);
and what appears in `app.log`.
Deliverable: a report with the confirmed cause and fix options, with the pros and risks
of each. Do not change any code for this item.

## 3. closeEvent: block closing the window while a search runs
Right now `MainWindow.closeEvent` says the search "will be stopped", but it closes the
window while `_search_thread` is still alive, and `aboutToQuit → ollama_manager.stop_server`
shuts down Ollama.
Wanted: if `_search_thread` is running (`isRunning()`), show a message along the lines of
"A search is running, please wait for it to finish" (in English, like the rest of the UI)
and call `event.ignore()`, with no Yes/No question. If no search is running, keep the
current confirmation exactly as it is.
Check:
- Cmd+Q and the red close button do not close the window during a sample search.
- Closing works once the search has finished.
- Closing with no search running works as before.
- Closing during an LLM reply is no worse than it is now. Describe what happens.
Confirm by running the app, not from documentation, that Cmd+Q goes through closeEvent.

## 4. _stage_single_file: symlink instead of a copy, plus cleanup after a crash
`specollate_runner._stage_single_file` (also used by `proteorift_runner`) copies the whole
input .mgf/.fasta into `paths.temp_dir()`.
a) Replace the copy with a symlink inside the same staging folder. If either engine does
   not work through a symlink, change nothing and tell me. Do NOT fall back to copying.
   You MUST confirm that neither SpeCollate nor ProteoRift writes anything into `mgf_dir` /
   `peptide_db` or opens the input file for writing: through a symlink, that would damage
   the user's original file. Compare the sha256 and mtime of the source files before and
   after the search, and check what is in the staging folder after the search.
   Check: run a real search with both engines on files that are NOT in sample_data. Copy
   the bundled sample .mgf/.fasta into a separate temp folder and call `run_specollate` and
   `run_proteorift` on those copies. The results (PSM counts, fdr_summary) must match a run
   made with the copy, before the change.
b) `mgf_stage` / `peptide_stage` are currently created before the `try`. If preparing the
   second file fails, the first staging folder is left behind. Move both inside the
   try/finally, in both runners.
c) Cleanup at startup: delete leftover `specollate_stage_*` / `specollate_patch_*` folders
   in `paths.temp_dir()`. Do it AFTER the QLockFile is acquired in `app_launcher.main()`,
   not earlier, so you never delete files that a running instance is using. Think about
   what else lives in `temp_dir()` (`crux.zip` and `ollama-darwin.tgz` while they download),
   and don't delete anything that may be in use. `shutil.rmtree` on a folder that contains
   a symlink removes only the link, not its target: confirm this by running it on a test
   folder.
   Check: create a fake `specollate_stage_xxx` folder with a symlink to a test file, run
   the cleanup logic, and confirm the folder is gone and the target file is intact.

## 5. Block a project folder inside the app's own folders
Today the user can pick a project folder inside `paths.data_dir()` (including the
workspace), `cache_dir()` or `logs_dir()`. Already confirmed by running the code:
- If project == workspace, "Save to project folder" fails with `SameFileError`.
- If the project is inside data_dir, `uninstaller.planned_removals()` skips the whole
  data_dir (Crux, Ollama, models and runs stay on disk), yet the user is told the app was
  deleted.
Wanted: one shared validator function in `paths.py` that rejects a path equal to any of
these folders or located inside one of them. Compare with `resolve()`, and handle symlinks
and macOS's case-insensitive file system. Call it in `StartWindow._choose_folder`, in
`StartWindow._launch` (in case a bad value is already saved in settings.ini), and in
`MainWindow._on_change_project_folder`. Show a clear message and don't save the value.
Do NOT reject a path that CONTAINS the app's folders (such as `~` or `~/Library`), but
check that the uninstaller handles that case correctly: it removes the app's folders and
leaves the project folder alone.
Check: do not touch the user's real settings.ini. Override `paths.project_dir` or use a
temporary settings file inside the test process. Run the validator on: the workspace, a
subfolder of the workspace, data_dir, cache_dir/tmp, logs_dir,
~/Documents/ProteomicsAssistant, ~, and a symlink that points at the workspace. Confirm
that `export_to_project` and `planned_removals` still work as before for allowed paths.

## 6. Documentation
Write a new `reports/2026-11-05_project-documentation.md` in the ROOT `reports/` folder,
in English, following the structure of the previous
`reports/2026-10-17_project-documentation.md`. It must cover:
- `paths.py` and the storage layout (the workspace, nothing in ~/Downloads any more,
  "Save to project folder", settings.ini);
- the StartWindow → SetupWindow → MainWindow startup order and the QLockFile;
- the uninstaller: what it removes and what it does not;
- the Ollama logic (the user's own Ollama if ≥ 0.9.0, otherwise a private 0.34.4 on port
  11435 with a SHA check);
- bundled_assets and prepare_bundle_assets.py;
- the Crux SHA check and `_safe_extract`;
- sandbox-exec: what is allowed and denied, the `working_dir_for` mirrors, rlimits, the
  minimal env, and the threat model, without overstating it;
- the onedir .spec, `THINK=False`, and the `qwen3:14b` model;
- the changes from items 1 and 3–5 of this session, plus the item 2 diagnosis as a known
  open bug.
Check every statement against the code. Afterwards, tell me that the copy in
`desktop_app/reports/` needs to be refreshed by hand. Also check `.claude/CLAUDE.md` for
anything that contradicts AGENTS.md and list it. Only edit it where the fix is obvious.

---

## At the end
- A summary for each item: what changed (file:lines), how it was checked, and what is
  still open.
- The `py_compile` result for every file.
- git commands for me to copy. Don't run them yourself.
