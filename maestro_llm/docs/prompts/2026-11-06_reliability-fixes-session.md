# Reliability fixes: audit items 1, 2, 3, 4, 5, 6 and 8

## Goal and scope

Fix the seven reliability/correctness issues below in the Proteomics Assistant. These numbers refer to the previous reliability audit, not to a new security audit. Do not implement item 7 (context-window management), sandbox security hardening, URL filtering, packaging changes, or unrelated refactoring.

The audit is a starting hypothesis, not proof of every claimed consequence. Reproduce the relevant behavior in the current code before fixing it. Distinguish reproduced failures, source-level findings, and untested risks in your final report. Do not repeat claims such as “Send is disabled,” “the app crashes,” or “GPU results become corrupt” unless the actual tested path demonstrates them. A single successful close-window experiment does not establish that all worker shutdown paths are safe; shutdown redesign is nevertheless outside this task.

Read the applicable AGENTS.md files first. Follow the project's graph-first code-discovery instructions and verify current source paths. Use Russian for communication with the user and for any necessary interview questions and answer choices. Keep the app's existing English UI and prompts in English.

## Project constraints

- Work in `desktop_app/`, which has its own Git repository. Source is under `src/proteomics_assistant/`, using absolute package imports.
- Relevant areas: `ui/main.py`, `ui/widgets.py`, `llm/workers.py`, `llm/ollama_client.py`, `sandbox/claim_guard.py`, and `search/percolator_runner.py`.
- Inspect existing changes before editing; preserve user work. Do not run `git add`, `git commit`, or `git push`.
- Do not run PyInstaller, rebuild, repackage, or modify generated build artifacts.
- Do not download large models or datasets or launch a full search without asking. Use small fixtures, mocked model calls, and controllable fake workers for reproduction and regression tests. Do not send real requests to Ollama when a stub will suffice.
- The LLM must remain an intent classifier/explainer and analysis-code author, not the source of search/FDR results. Preserve deterministic searches and real Crux/Percolator calculations.
- Keep Crux's existing x86_64/Rosetta execution unchanged.
- Edit prompt text narrowly. Only change wording directly necessary for items 3, 6 and 8; preserve unrelated deliberate wording. Do not change model selection or generation settings.
- After every source edit, run `python3 -m compileall -q src scripts run.py` from `desktop_app/`. This checks syntax, not behavior; run focused regression checks as well.
- Put temporary reproduction artifacts in the environment's approved temporary directory. Do not modify actual user results, settings, or analysis targets to run tests. Use isolated fixtures/mocked storage instead.

## 1. Handle text-decoding errors without breaking the UI flow

Starting points:
- `ui/main.py`: `_mgf_scan_numbers_cached`, `_random_scan_note`, and their send-flow callers.
- `ui/widgets.py`: `AnalysisCard._load_table` and its callers.

Current concern: MGF reading uses the default text encoding, CSV preview assumes UTF-8, and relevant handlers catch only `OSError`. A non-UTF-8 byte can raise `UnicodeDecodeError` through a Qt callback. Behavior depends on the entry point's exception hook: do not assume every path aborts the app.

Requirements:
- Handle non-UTF-8 data deliberately. Prefer strict UTF-8 first, followed by a documented fallback or a clear, user-visible decoding error. If replacement decoding is used for preview, warn about it; never silently alter scientific identifiers or overwrite the input file.
- Never use replacement-decoded identifiers as if they were exact values for spectrum selection. If only part of a file can be handled reliably, clearly state that limitation; otherwise stop the affected action cleanly.
- Handle missing/unreadable files through the same predictable UI error path.
- A failure must not leave a stuck busy indicator, a misleading empty bubble, duplicated unanswered history entries on retries, or an inconsistent pending-target note. Check the actual state transitions rather than broadly rewriting history handling.
- One failed preview must not hide the remaining valid artifacts from that analysis call.

Tests: tiny valid UTF-8 fixtures, a non-UTF-8 byte in an MGF TITLE, a non-UTF-8 CSV, and a missing file. Verify both the exception boundary and the resulting UI/history state, without a live model.

## 2. Make CSV preview resilient to oversized fields

Starting point: `AnalysisCard._load_table` currently calls `list(csv.reader(f))`, then displays only the first 50 data rows. A field above Python's CSV field-size limit can raise `csv.Error`, which is not an `OSError`.

Requirements:
- Catch `csv.Error` and show a useful fallback explaining why preview is unavailable; retain access to the real output file and other artifacts.
- Use bounded preview parsing rather than loading an arbitrarily large file entirely into UI memory. Do not solve this by removing the field-size limit or setting an effectively unlimited value.
- Preserve normal preview behavior. If exact row counts or “Copy table” require a change, keep their labels truthful: copying the preview must not be labeled as copying the full file. A minimal acceptable fallback is to offer opening the real file instead of full-table clipboard copying when that cannot be done safely within the preview limits.
- Do not truncate, rewrite, or discard the saved CSV itself.

Tests: a field longer than 131072 characters, an ordinary CSV, an empty CSV, and a file exceeding the preview row limit. Verify that the parser stops at the intended preview boundary and other cards still render after a preview failure.

## 3. Correct false positives in file-claim validation

Starting points: `sandbox/claim_guard.py` and `ToolChatWorker._finalize` / `_request_correction` in `llm/workers.py`.

Current concern: any mention of a CSV/image filename absent from `written_this_turn` is treated as a fabricated saved-file claim. An honest statement such as “I read your file results.csv” is rejected, as is a reference to an artifact from an earlier turn.

Requirements:
- Distinguish a reference to an input/existing artifact from a claim that a new artifact was created or saved in this turn.
- Keep the check deterministic. Do not add an LLM-based validator, disable the guard, or treat every mentioned filename as verified.
- Preserve detection of explicit unsupported creation/saving claims, including plain prose, not just Markdown links. Preserve unrelated table/image guard behavior unless a narrow necessary correction is documented.
- If existing-file evidence is needed, pass it explicitly from trusted application state or actual file/tool observations. Do not derive existence from the model's own assertion or confuse “exists” with “written this turn.”
- Keep corrective model calls focused on genuine violations so a legitimate input-file reference does not erase a useful answer.

Tests must distinguish: input-file reference; verified earlier artifact reference; real artifact saved this turn; fabricated “I saved missing.csv”; fabricated “the saved files are: missing.csv”; and a combination of a legitimate reference and a fabricated saved-file claim. Include directory-qualified filenames and confirm that existing unrelated guard tests still pass.

## 4. Prevent search/chat overlap through upload cards

Starting points: `MainWindow._set_busy`, `_on_run_requested`, `_on_sample_requested`, `_start_search`, `_launch_search`, and `UploadCard`.

Current concern: an already-open upload card can launch a search during an active model reply. Search startup unloads the model, but an older chat callback can later clear busy state or another model request can reload it while the search is using memory.

Requirements:
- Enforce mutual exclusion at action-handler level, not only through disabled buttons: no search/sample launch during another active operation, and no model request while a search is estimating or running.
- Cover the estimation phase, sample path, router, ordinary chat, tool chat, and result explanation. Keep the legitimate internal transition from search completion to its explanation working.
- Maintain the existing ability to chat while an idle upload card is waiting for files; temporarily disable its launch controls during the chat, then restore them appropriately.
- Avoid breaking a card that has already launched or reviving a retired card. Do not rely on a single broad `setEnabled(True)` that bypasses its existing file/running validation.
- Prevent stale completion/error signals from resetting the state or busy indicator of a newer operation. Use narrow ownership checks or operation identity where necessary, not a large concurrency rewrite.

Tests with controlled workers: start chat with an idle upload card present, attempt Run and Sample both via buttons and handlers, complete/fail/cancel chat, then start a search. Verify a second launch is rejected throughout estimation/search and no model is invoked during those phases. Test a delayed callback from a previous operation.

## 5. Prevent conflicting restore/target-switch actions while busy

Starting points: the “Past results…”, “Analyze folder…” and “Analyze file…” actions; `restore_run`; `_set_analysis_target`; and operation-state handling in `ui/main.py`.

Requirements:
- Disable actions that can start a second analysis or switch its target during active work. Reject programmatic/reentrant calls at their public action boundaries too, before opening dialogs or mutating state.
- Check busy state again after modal dialogs where necessary: Qt processes events while a dialog is open.
- Restoring a run while idle must still work, including the startup restore flow.
- A rejected action must not alter history, analysis target, pending results, workers, or the current streaming bubble.
- After completion/failure/cancellation, controls should recover according to the current operation, not a stale callback. Coordinate this with item 4 rather than introducing conflicting busy-state mechanisms.
- Do not unnecessarily block harmless actions, such as changing the export destination, unless you identify a concrete conflict within this scope.

Tests: attempt restore and file/folder selection while routing, chatting, analyzing, estimating, searching, and explaining results; then confirm they work again when idle. Assert worker/bubble/history ownership is not overwritten.

## 6. Keep turn-local tool-stop instructions out of persistent history

Starting point: after `MAX_TOOL_ROUNDS`, `ToolChatWorker.run` appends a system message beginning “Stop calling tools now.” `_finalize` then emits `messages[start_len:]`, which includes that instruction for persistence.

Requirements:
- Keep the forced-summary instruction local to the current completion request. Exclude it from emitted history additions without losing real assistant/tool messages and results.
- Do not filter messages by broad role or by matching arbitrary text prefixes; construct the temporary completion request separately or explicitly identify transient messages.
- Preserve the round limit, forced final summary, cancellation behavior, and file-claim validation.
- No other turn-local correction/summary instruction introduced by this fix should leak into persistent history.

Tests with stubbed model calls: exhaust all tool rounds, inspect the forced-summary request, then inspect emitted history additions. Assert the instruction is present only in the former, actual tool results are retained, and the next turn can still use tools. Also test the normal early-final-answer path.

## 8. Correct PSM-versus-peptide reporting without changing FDR calculations

Starting points: `_summarize`, `PERCOLATOR_GLOSSARY` and `RESULT_EXPLAIN_SYSTEM_PROMPT` in `search/percolator_runner.py`; related explanation/analysis prompts in `llm/ollama_client.py`.

Current concern: `confident_target_ids` counts passing rows from `percolator.target.psms.txt`, i.e. PSMs, while explanation wording instructs the model to say “we confidently identified N peptides.” Several PSMs can correspond to the same peptide.

Requirements:
- Preserve the existing deterministic summary calculations and JSON key compatibility, including old saved `fdr_summary.json` files. Do not silently redefine `confident_target_ids`, change thresholds, or replace PSM-level q-values with peptide-level q-values.
- Document and describe `confident_target_ids` as the number of passing target PSMs at `reported_at_q_value`, not the number of distinct peptides.
- Describe `unique_peptides` as distinct peptide sequences among those passing PSMs. Do not imply a separately computed peptide-level FDR estimate for that count.
- Correct directly conflicting glossary/explanation wording and inspect related default analysis instructions for the same confusion. `percolator.target.peptides.txt` is a separate peptide-level output: do not claim its row count must equal the PSM-derived summary's `unique_peptides`, or that every row passes the selected threshold without checking q-values.
- Leave all unrelated prompts and search/scoring behavior unchanged. If a scientific interpretation beyond this distinction is needed, ask the user in Russian before expanding scope.

Tests: a synthetic PSM list with several passing PSMs for one peptide, a second passing peptide, and a failing PSM. Confirm the PSM count differs from the unique sequence count and that the numbers remain unchanged by the fix. Check zero-passing results and older summary dictionaries too. Verify the actual explanation request uses the corrected wording; do not claim a real model response was tested if only request construction was tested.

## Mandatory regression-prevention workflow

These fixes must not be considered complete merely because their original reproductions stop failing. Actively look for regressions caused by each proposed change before implementation, during implementation, and after integration. The scenarios below are potential failure modes to investigate, not assertions that the current code has these bugs.

1. Before editing each item, inspect its callers, state mutations, signal connections, error paths, and shared helpers. Record the intended behavior that must remain unchanged and the specific regressions the proposed fix could introduce. For items 4 and 5, write a compact state/transition table covering idle-with/without-upload-card, routing, chatting, tool execution, estimation, search, and explanation, plus cancellation and failure exits.
2. Establish focused baseline tests on current code. Where practical, show a failing reproduction before the fix and the same test passing afterward. Preserve positive cases too; making an operation silently do nothing is not a fix.
3. Implement in small coherent changes. Items 4 and 5 share operation ownership and should be designed together. After each change, run its targeted tests and tests for touched shared code. Fix regressions caused by this work within scope before proceeding; do not conceal failures with broad exception swallowing or by weakening assertions.
4. Test real application handlers and signal wiring as well as pure helpers. Mock expensive external boundaries, not the state machine being tested. A fake worker must reproduce the signal shape, ordering, cancellation, and lifetime behavior relevant to that test. Process queued Qt events explicitly; avoid sleep-based timing assertions. Retain running QThreads until they have actually finished; any test-created workers must finish or be safely joined during cleanup.
5. After all changes, run the complete focused regression suite together and repeat the race/order-sensitive scenarios with controlled event orders. Check that fixtures, mocks, settings overrides, signal connections, and CSV parser settings do not leak across tests. Review the final diff for changes outside scope and accidental edits to calculations, prompts, or persisted schemas.
6. If a meaningful check cannot be run, mark that item as partially verified and explain the gap. Do not claim a guarantee of zero bugs, frozen-app compatibility, or live-model correctness from compilation or stubs. Ask the user before any additional live/full-search/build validation requiring authorization.

## Potential regressions to anticipate and test by item

### Item 1: decoding and error recovery

- A fallback can silently replace TITLE/protein identifiers, misidentify spectra, or mask a genuinely damaged file. Test that decoding policy is explicit and that the original file's bytes remain unchanged after both successful and failed attempts.
- BOM handling can prevent recognition of the first MGF marker or alter a CSV's first column name. Include UTF-8 with BOM, normal Unicode identifiers, CRLF, and a decoding error late in the portion actually read. Handle unsupported encodings predictably rather than claiming universal encoding detection.
- Rollback can accidentally delete an earlier successful history entry or lose the attachment note. Test failure followed by retry and by selection of a different file; verify exactly which history entries and pending notes are preserved.
- A cached scan list can become stale or retain invalid partial results. Test replacing a fixture in place with a changed size/mtime and ensure a failed parse does not become a successful cached selection. Do not broaden caching changes beyond what is necessary.

### Item 2: bounded CSV preview

- A row limit alone does not bound a huge header, wide rows, or large multiline quoted fields. Define finite column/field/input-byte or equivalent parsing limits as appropriate and fail gracefully before creating an oversized Qt table. Do not change global `csv.field_size_limit` without restoring it and considering other readers.
- Reading physical lines as CSV rows corrupts quoted newlines and commas. Include quoted multiline cells, CRLF, header-only files, blank input, and rows shorter/longer than the header; define a truthful fallback for columns that cannot be displayed.
- Preview truncation can produce a false exact row count or silently change “Copy table” semantics. Test exactly at the row limit and one row beyond it. Any lookahead must also respect parsing bounds; never scan the rest of the file solely to obtain an exact count in the UI thread.
- An oversized/invalid CSV must not prevent the next valid image or artifact from rendering. Verify Open/Save access remains available as applicable, and that a missing file is not reported as successfully previewed or copied.

### Item 3: claim-guard changes

- Allowing input/previous filenames too broadly can accept “I saved input.csv” when that file was only read. Test the same filename as input-only, previously created, and actually written this turn. Existing-file evidence must not authorize a current-turn creation claim.
- Basename-only matching can confuse two different directories; filename normalization can break spaces, Unicode, punctuation, or case-sensitive paths. Test these cases with a documented matching policy and without expanding unbounded filesystem access.
- A sentence-level exemption can hide a fabricated claim next to a valid reference. Test mixed sentences, multiple filenames, negated statements (“I did not save missing.csv”), and hypothetical requests (“Would you like me to save missing.csv?”). Record limitations of deterministic language matching rather than pretending it understands arbitrary prose.
- Verify a real violation still triggers one bounded correction attempt, a valid corrected reply is kept, and a still-invalid reply uses the factual fallback. Verify ordinary references cause no corrective request and cancelled correction requests emit no late answer.

### Items 4 and 5: operation ownership and UI actions

- A simple `if busy: return` in an internal helper can block legitimate transitions already marked busy: router to chat, estimation to search, search to explanation, or idle restore to tool chat. Test each end-to-end transition through the actual connected handlers, not only isolated entry-point rejection.
- Double clicks and already-queued signals can launch duplicate workers before controls repaint. Test repeated Run/Sample/restore/send actions in the same event cycle; verify only the intended operation starts, the selected engine stays correct, and older cards cannot launch a different engine by reusing global pending state.
- Re-enabling a parent widget can revive a retired/running upload card, erase selected parameters, or enable Run without both files. Verify valid/invalid file combinations, sample availability, engine switching, and preservation of selected paths and parameters after chat success, failure, and cancellation.
- Stop may return the UI to idle before the old worker or sandbox call actually stops. Test Stop followed immediately by a new chat, search, and target change. Establish when starting each action is genuinely safe; retaining a worker reference and ignoring its signals alone does not prevent concurrent file/model work. Avoid forced thread termination and do not introduce the deferred persistent-worker design.
- Queue stale chunk, tool-result, status, success, error, and finished signals after a newer operation starts. None may overwrite the newer bubble, history, target, pending results, controls, or busy indicator. Keep expected output from the currently owned operation.
- A modal picker/restore dialog can complete after state changes, or be cancelled with no selection. Test reentrancy, cancellation, startup restore, and failed/missing run folders; rejected/cancelled selection must be a no-op on application state.
- Search explanation can fail independently after a successful search. Ensure real results remain accessible/exportable and pending results are not stranded or attributed to a later run. Do not depend on an LLM successfully explaining the run to expose its files.
- Test repeated idle → operation → idle cycles, including failures in estimation, search, and explanation. Record control states and worker/model invocation counts, not just the absence of exceptions. Keep search cancellation/shutdown semantics unchanged unless a narrow change is required for these fixes and explicitly documented.

### Item 6: transient messages and tool history

- A shallow copied message list can still mutate nested caller data. Compare the caller's messages before and after the worker; preserve assistant/tool ordering and any tool-call identifiers required by the current client API.
- Filtering all system messages can remove the real system prompt; filtering by text can delete legitimate user/tool content quoting the instruction. Include both cases and assert only explicitly transient instructions are excluded from persistence.
- Test zero tool calls, an early final answer, all rounds exhausted, several tool calls in one reply, failed tool execution, forced-summary failure, and cancellation before/after the summary request. Retain the real history according to the existing failure/cancellation contract without duplicating the final assistant response.

### Item 8: scientific wording and compatibility

- A prompt edit in one engine can leave contradictory inherited wording in the other. Inspect the actual composed SpeCollate and ProteoRift explanation requests and default analysis instructions, not merely a single constant.
- Zero PSMs at 1% and positive PSMs at a looser selected threshold must not be described as positive results at 1%. Test an all-zero case and a looser-threshold case, with the correct `reported_at_q_value` and corresponding counts.
- Renaming keys or recomputing peptide counts would break old summaries and change scientific results. Compare complete deterministic summary outputs before/after for the same synthetic inputs, and verify representative older saved schemas can still be consumed without rewriting them.
- Verify distinctions among passing PSM count, distinct sequences among passing PSMs, and peptide-level output/FDR remain explicit. Test that the constructed instructions do not promise the LLM will always obey; without a live-model test, report only that prompt construction and deterministic results were verified.

## Integrated acceptance checks

In addition to per-item tests, exercise these combined paths with isolated fixtures and stubbed model/search boundaries:

- Select a malformed MGF → request random spectra → observe a clear error → select a valid file → retry successfully, with clean history and usable controls.
- Produce an oversized/undecodable CSV plus a valid image in one analysis result → see a preview warning and the image → access/export the actual files without modifying their content.
- Read an existing CSV → answer with its name without correction → falsely claim a new saved file in a separate turn → reject/correct the false claim.
- Open an upload card → start chat → reject Run/Sample/restore/target switching → finish or cancel chat → safely launch the intended search exactly once → explain or fail to explain → still access/export the real results.
- Exhaust tool rounds → persist only real conversation/tool evidence → start the next analysis turn → tools are offered again with no leaked turn-local instruction.
- Restore an older result with repeated PSMs per peptide → construct a scientifically accurate explanation request → continue analysis without changing saved numbers or schemas.

For each item, provide a compact verification row: original reproduction; unchanged positive behavior; introduced-regression checks; actual result; remaining gap. Do not mark an item fully verified if a relevant regression test is failing or was skipped. Repair failures caused by these changes, rerun the affected checks and then the integrated suite, or explicitly stop and explain the blocker instead of declaring success.

## Completion criteria and handoff

Implement the narrow fixes, then run focused behavioral regressions and the compilation command. Do not call a successful compile a passing behavior test. Prefer small maintainable tests with the standard library and controllable Qt/model stubs; avoid adding a large new testing/tooling stack.

Finish in Russian with:
1. A short list of the changes for items 1, 2, 3, 4, 5, 6 and 8, with current file paths.
2. Reproduction and regression commands actually executed and their results.
3. Anything not reproduced or not tested, especially live Ollama, full searches, and the frozen app.
4. Any remaining limitations or decisions requiring user input.
5. The per-item regression verification rows, including the combined acceptance checks and any skipped checks. Clearly distinguish tested behavior from residual risks; do not claim that every possible new bug has been ruled out.

Do not implement item 7, perform a security redesign, or start additional audit work after these fixes.
