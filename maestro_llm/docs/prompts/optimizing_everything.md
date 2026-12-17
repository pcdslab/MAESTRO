# Task: behavior-preserving simplification of desktop_app/python_codes/

Read AGENTS.md first and follow all standing rules (no git add/commit/push, no PyInstaller
build, py_compile after every edit, run from desktop_app/python_codes/). Do NOT use
git stash / checkout / reset: the working tree has large uncommitted changes that are the user's work.

Goal: remove duplication WITHOUT changing behavior. Every user-visible string, every prompt
text sent to the model, every result-dict key/value, every file path the app writes, and every
signal connection count must stay identical, except for the explicit decisions listed below.
If a change cannot be proven behavior-identical, skip it and report why. Do not add features.
Do not shorten comments (user decision). Do not touch prompt wording in ollama_client.py.

## Workflow
Work in 4 groups (A→D). After each group: py_compile every touched file, run that group's
verification, then STOP and report: what changed (files, line counts), what was verified and how,
and anything skipped. Wait for the user's "ok" before the next group.

## Step 0: baseline (before any edit)
1. Copy the current code: `cp -R python_codes "$TMPDIR_OPENCODE/baseline_python_codes"`
   (use the session's approved temp dir). Behavior comparisons run against this copy.
2. Record golden outputs from the baseline:
   - Sample searches: run_specollate_sample() and run_proteorift_sample() (Crux needed; run in
     background, they take minutes). Save the result dicts as JSON. Note which keys exist and
     their types. execution_time/output_dir/timestamps will differ, the rest must not.
   - Failure paths: run_specollate("x.txt","y.fasta"), run_proteorift("x.txt","y.fasta"), and
     the same with a wrong .fasta extension. Save the dicts.
   - Sandbox: code_sandbox.run_code on (a) a real run dir, printing a pandas head; (b) code
     that prints nothing; (c) a disallowed import; (d) non-str code; (e) a run_dir outside the
     workspace; (f) a timeout (`while True: pass`, timeout=3). Save the dicts.
   - Prompt snapshot: an offscreen script (QT_QPA_PLATFORM=offscreen) that builds MainWindow,
     monkeypatches workers.ToolChatWorker/StreamChatWorker (as imported in main) with a recorder
     that saves (class, messages, run_dir, kwargs) and does not start a thread, then drives
     _on_router_result("chat") for 4 states: no target; analysis folder; non-mgf file;
     .mgf file. Also restore_run(<a real RunEntry>). Save every recorded call.
   These are the reference for "identical".

## Group A (mechanical, low risk)
A1. Delete unused `ollama_manager.active_host()` and `is_private_server()`, plus
    `ollama_client.ANALYSIS_ADDENDUM` and its comment. First grep the WHOLE repo (root scripts,
    .spec, reports, prepare_bundle_assets.py) for each name. Delete only if there are zero uses.
A2. main.py: move `from workers import ...` (mid-file, after _mgf_scan_numbers) up to the
    other imports. workers imports no main, so this creates no cycle. Verify that main imports.
A3. workers.py: move `_ATTACHMENT_NOTE` next to `_SCAN_OR_TITLE_REFERENCE` (class attributes,
    so order has no runtime effect).
A4. code_sandbox.run_code: add `_fail(error, stdout="", stderr="", files_written=None)` that
    returns the exact same dict shape {"ok","stdout","stderr","error","files_written"} with the same
    key order, and use it for all the hand-written failure dicts. The success dict and its
    optional "note" stay as they are. Keep the stdout/stderr truncation exactly where it is now.
A5. run_history.py: replace `import proteorift_runner/specollate_runner` and their
    OUTPUT_DIR with `paths.engine_output_dir("specollate"/"proteorift")`. Note:
    engine_output_dir does not mkdir. This matches today (OUTPUT_DIR was never mkdir'd at
    import). Fix the module docstring line that names OUTPUT_DIR. Do not claim a speedup.
A6. setup_window.py: drop the `_downloading` class attribute and the read of the worker's
    private attribute. Change `progress_update` to `pyqtSignal(str, int, int)` (what, done,
    total). In run(), pass `progress=lambda d, t: self.progress_update.emit("Ollama", d, t)` to
    ensure_server_running and emit (REQUIRED_MODEL, completed, total) in the pull loop.
    _on_progress(what, completed, total) must render the identical label text.
    Check that install_private_ollama/_download_verified call progress(done, total) positionally.
Verify A: py_compile all; import every module; rerun the sandbox golden cases (must match
exactly except timing); run list_recent_runs() before and after (same entries); offscreen
SetupWindow: call _on_progress("Ollama", 5e8, 1e9) and check the label text.

## Group B (error display, Ollama, downloads)
B1. Error text, decided by the user as "flag instead of string matching". The goal is to remove
    `error.startswith("The local")` in main._on_chat_failed. Approach: workers emit the RAW
    exception text (remove workers._error_text). main decides once, at display time:
    `described = ollama_manager.describe_failure(error)`, then show `described` if it is set,
    otherwise `f"Model error: {error}"` (chat/explain) or `f"Could not reach the model: {error}"`
    (router). The visible text must be identical to today for both a crash-like error and a
    normal error. Do NOT add describe_failure to CallableWorker: search errors go through it
    and markers like "exit status"/"segmentation fault" would mislabel them as an Ollama crash.
    setup_window keeps its own call. Check that describe_failure is safe to call from the GUI
    thread (it reads _server_process.poll() and globs DiagnosticReports, which is cheap).
    Verify: unit-call _on_chat_failed/_on_router_failed offscreen with
    "llama runner process has terminated" and with "some other error"; compare the bubble text
    with the baseline.
B2. ollama_manager: extract `_spawn_serve(binary, env) -> Popen` (opens the serve log in
    append mode, Popen with stdout/stderr to it) and `_wait_ready(host, proc, timeout) -> bool`.
    _start_serve keeps: setting the global _server_process, writing the pid file only for
    PRIVATE_HOST, the 30 s timeout, and both RuntimeError messages word for word.
    remove_model_from_user_ollama keeps: NOT touching the global _server_process, the ~20 s wait
    (40×0.5), silently continuing on timeout, and terminate() in finally. Extract
    `_user_env()` for `{k: v for k, v in os.environ.items() if k != "OLLAMA_HOST"}`.
    Verify: with the user's Ollama running, ensure_server_running() picks USER_HOST. Do not run
    remove_model_from_user_ollama against the real model. Instead, verify it by monkeypatching
    ollama.Client.delete.
B3. Shared verified download: new module `verified_download.py` with
    `sha256_file(path)`, `download(url, dest, expected_sha256, progress=None)` (deletes dest
    and raises on mismatch) and `is_verified(marker_path, sha)` / `mark_verified(marker_path, sha)`.
    Keep each caller's user-visible error message unchanged (pass a description, or catch and
    re-raise with the old text; compare the strings). Crux: the marker is still written only
    AFTER the _runs() check passes. Ollama: the marker is still written into staging before the
    rename. prepare_bundle_assets.py: use sha256_file; it imports via sys.path like
    bundled_assets. Check that the .spec picks up the new module through normal import analysis
    (grep hiddenimports/excludes).
    Verify: offline test with a local file:// URL (or monkeypatched urlopen) for the match and
    mismatch cases; the mismatch must delete the file and give the same message as baseline;
    find_crux() still finds the existing verified install; ollama _private_installed()
    is unchanged on this machine.

## Group C (search runners)
C1. New module `search_common.py`. Move from specollate_runner: `pick_device`,
    `_is_mps_capacity_error`, `_MPS_CAPACITY_MARKERS`, `_stage_single_file`,
    `_run_with_mps_fallback`. Add shared `build_result(...)`, `empty_result(...)`,
    `check_extensions(mgf_path, fasta_path) -> str | None`.
    Keep re-exports in specollate_runner (`pick_device` and `estimate_runtime_bucket` are
    imported by main.py) so main's imports do not change, or update main deliberately.
    proteorift_runner imports from search_common, no longer from specollate_runner.
    RISK: proteorift_runner will no longer import torch/specollate at import time indirectly.
    Check that ProteoRift still imports and runs (the sample run covers this).
C2. build_result: the two copies differ only in how pins are found. Take `pins: dict | None`.
    SpeCollate passes {"target_pin","decoy_pin"} only when both run_dir/target.pin and
    run_dir/decoy.pin exist (as today). ProteoRift passes what search() returned. Keep:
    "note" text, writing fdr_summary.json only when fdr_analysis exists, generated_files listed
    after the summary is written, and SpeCollate's result["search_params"] added after.
C3. empty_result: user decision is output_dir="" for both engines on pre-run failures
    (SpeCollate currently returns the engine folder). This is the ONE intended behavior change
    in this group. Before making it, check every consumer of result["output_dir"] when
    success=False: main._on_search_finished (last_result.output_dir drives
    _refresh_target_chip and run_dir for the next chat turn; an empty string is falsy, so this
    becomes "no target" instead of "the engine folder"), _add_results_card (already returns
    early when generated_files is empty). Report what the chip/next turn does now.
    Keep each engine's "device" value as today (SpeCollate: pick_device(); ProteoRift: "cpu"),
    and the check order (ProteoRift checks "installed" before extensions).
C4. _run_with_mps_fallback: fold the two identical "retry on CPU" blocks into one inner helper.
    Keep the print message, the 0.5 s sleep, mps_oom_seen.clear() first, and the exact return
    tuples, including ("cpu", str(retry_exc), True).
C5. Remove the now-trivial `_new_run_dir()` wrappers and `OUTPUT_DIR` constants only if
    grep shows no remaining users (run_history was changed in A5).
Verify C: rerun both sample searches and all failure-path calls; diff against baseline
(ignore execution_time, output_dir timestamp, and the intended C3 change). Percolator must still
run and fdr_summary.json must exist with the same keys.

## Group D (main.py)
D1. Engine state: replace `pending_specollate` + `pending_engine` + `specollate_launched_flag`
    + `proteorift_launched_flag` with `pending_engine: str | None` (set when the card is
    shown, cleared at the same two places where pending_specollate is set to False today:
    _on_search_failed and _on_search_finished) and `running_engine: str` (set where
    _set_launched_engine is called). Today _on_search_failed leaves pending_engine set and only
    clears pending_specollate. Clearing pending_engine there must not change anything: check
    every read. The "Waiting for files in the card above" guard must trigger in exactly the same
    states as before (card shown, search running).
D2. One helper `_launch_search(engine, run_fn, *args)` for _start_search and
    _on_sample_requested: a table {engine: (run_fn, sample_fn)}. Keep the different bubble texts,
    busy texts, `before=unload_model`, and that only SpeCollate gets search_params.
D3. `_start_tool_chat(messages, run_dir, **kwargs)`: creates ToolChatWorker and connects
    tool_ran, status_changed, finished_ok, failed exactly once, then starts it. RISK: in
    _on_router_result, finished_ok/failed are connected after the if/else for BOTH worker
    types. Restructure so each signal is connected exactly once per worker. A double connection
    would append the reply to history twice. Assert this in the offscreen test (count history
    entries after one fake finished_ok emit).
D4. `_set_analysis_target(analysis_dir, analysis_file, mgf_output_dir=None)`: sets the 3
    context keys, calls _save_analysis_target(dir, file), and calls _refresh_target_chip(). Use it
    in folder pick, file pick, _on_search_finished, and restore_run. Keep each site's ordering
    relative to other side effects (e.g. file pick computes the .mgf spectra dir first).
D5. Extract the system-prompt / run_dir selection from _on_router_result into a method that
    RETURNS (system_prompt, run_dir, read_paths, is_mgf) or an error, and leaves the UI alone.
    The caller handles the error UI exactly as _sandbox_dir_for does today. Prompt strings must be
    byte-identical. Leave the .mgf branch's own read_paths/is_inside_workspace logic and the
    `Path(spectra_dir).mkdir(...)` as they are (deliberately not unified with working_dir_for).
Verify D: rerun the Step 0 prompt-snapshot script and diff every recorded call against
baseline (must be identical). Offscreen scenarios: router→"specollate" shows the card; a second
run request while pending shows the waiting bubble; fake search success/failure clears state;
Stop during a chat turn; restore_run. Then live checks with Ollama (qwen3:14b): the router on
"what is ProteoRift?" (CHAT), "run SpeCollate on my files" (SPECOLLATE), "search with
ProteoRift" (PROTEORIFT); one real ToolChatWorker turn on a sample run dir ("how many peptides
pass q<0.01?") that produces a real sandbox call.

## Explicitly out of scope
- Unifying .mgf with working_dir_for; describe_failure inside CallableWorker; shortening
  comments; changing prompt text; sandbox profile, symlink mirrors, _safe_extract,
  planned_removals, syntax autofixes, claim_guard; Crux/Rosetta.
- Persistent background worker (deferred, ask first).

## Final report
For each item: done / skipped (why), the files touched, and the verification evidence. List the
one intended behavior change (C3). New modules (search_common.py, verified_download.py) should
be mentioned in root reports/ and .claude/CLAUDE.md. Ask before editing docs, and remind the
user that desktop_app/reports/ is a hand-synced copy. End with copyable git commands; do not
run them.
