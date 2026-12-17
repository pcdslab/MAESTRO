# Follow-up fixes: Stop hang, weakened claim guard, test runnability

## Context and scope

The previous session (prompt: `docs/prompts/2026-11-06_reliability-fixes-session.md`) left uncommitted changes in `ui/main.py`, `ui/widgets.py`, `ui/restore_dialog.py`, `llm/workers.py`, `llm/ollama_client.py`, `sandbox/claim_guard.py`, `search/percolator_runner.py`, plus a new `tests/test_reliability.py`. Those changes are the user's current work: build on them, do not revert them, and keep their verified behavior (decoding errors handled, bounded CSV preview, mutual exclusion of search/chat/restore/target switching, no leaked "Stop calling tools now" message, PSM-vs-peptide wording, results card shown right after a search).

A follow-up audit (2026-11-07) found three new problems introduced or left by that work. Fix exactly these three. Do not work on audit item 7 (context-window size), sandbox security hardening, link handling in `MarkdownView`, packaging, or unrelated refactoring.

Read the applicable `AGENTS.md` files first and follow them (graph-first code discovery, no `git add/commit/push`, no PyInstaller build, careful prompt edits, reproduce bugs by running code). Communicate with the user in Russian; if a decision is needed, ask in Russian with Russian answer options. Keep the app's UI text and model prompts in English.

The user has already decided two design questions (recorded below as "User decision"). Do not reopen them; if you find they cannot be implemented as stated, stop and explain why in Russian before choosing something else.

## 1. Stop can leave the app blocked indefinitely

### What was observed (reproduced)

- `MainWindow._set_busy(False)` now keeps the UI busy while any worker in `_live_workers` is still running, so Stop waits for the old QThread to really finish. This was added on purpose, to prevent two model/sandbox/search operations from overlapping.
- But the Ollama client has no timeout (`ollama_client._client._client.timeout` is `Timeout(timeout=None)`), and cancellation is only checked in `_collect_stream` / `StreamChatWorker.run` when a chunk arrives.
- Reproduction used for the audit: a local TCP server that accepts the connection and never answers, `ollama_client.set_host(...)` pointed at it, `classify_search_intent` patched to return `"chat"`, a message sent, then `_on_cancel_clicked()` after 2 s. Fifteen seconds after Stop: `busy = True`, Send disabled, no Stop button, one live worker. The only way out is to quit the app.
- With a real Ollama the same wait lasts until the first token arrives (prompt processing with `NUM_CTX = 16384`, or a cold model load), and indefinitely if the server hangs. This part was inferred from code, not measured.

### User decision

Stop must abort the in-flight model request immediately (the user should get control back within about 1–2 seconds), and there must additionally be a timeout so a server that never answers ends the request with an error instead of hanging forever.

### Requirements

- Make every model request the chat window starts abortable from Stop while it is still waiting for headers or the first chunk, not only between chunks. This covers the router (`classify_search_intent` via `CallableWorker(pass_should_stop=True)`), `StreamChatWorker` (plain chat and result explanation), and `ToolChatWorker` (`chat_with_tools`, `chat_once`, and the claim-guard correction call).
- Find out how the installed `ollama` Python client and its `httpx` transport can be interrupted from another thread (for example by closing the specific response/stream or a per-request client from the UI thread through the worker's `cancel()`). Check the installed library versions and their real behavior; do not rely on assumptions. Do not use `QThread.terminate()` or anything else that kills a thread mid-execution.
- The abort must actually end the HTTP connection, so Ollama stops generating. `OLLAMA_NUM_PARALLEL=1` means an abandoned request would otherwise delay the next one. Keep the mutual exclusion from the previous session: the UI is released only when the worker has really finished, and that now has to happen quickly.
- An aborted request must end silently as a cancellation: no error bubble, no history change beyond what `_on_cancel_clicked` already rolls back, and no late signal reaching a newer operation. Exceptions raised by the forced close must be recognized as cancellation, not shown as "Model error".
- Add a timeout so a server that accepts the connection but never answers does not wait forever. Choose the values deliberately:
  - Connect timeout: short.
  - Waiting for the first chunk: long enough for a legitimate cold model load plus processing a full 16k-token prompt on Apple Silicon. Measure or justify the value, don't guess a small one; a too-short timeout would break normal use. If you cannot measure it, make it generous and document the reasoning.
  - Between chunks: also bounded.
  - The timeout must surface through the existing error path (`ollama_manager.describe_failure` / `_on_chat_failed` / `_on_router_failed`) with a clear message, and the UI must become usable again.
- Do not change `unload_model`'s best-effort behavior in a way that could block a search start, and do not change model pulling/health checks in `ollama_manager.py` or the setup window unless they share the changed client and are demonstrably affected. If they are, keep their current semantics (a model pull must not get the chat timeout).
- Tool calls in the sandbox: `code_sandbox.run_code` has its own 30 s timeout. Check what Stop does while a sandbox subprocess is running. If the subprocess can be terminated on cancel with a small, contained change that keeps `sandbox-exec` semantics and does not report partial output as a result, do it. Otherwise keep the bounded wait, show the "Stopping — waiting for active work to finish" status, and report this in the handoff. Do not redesign the sandbox.
- Quitting after Stop: check that closing the window while a cancelled worker is still finishing does not abort the process (Qt aborts if a running QThread is destroyed). The previous behavior of `closeEvent` / `_quit_during_search` must stay unchanged for running searches.

### Regressions to check

- A normal reply still streams completely and is not cut off by the new timeouts, including a long reply and a slow first token within the chosen limit.
- Stop during each phase: routing, plain chat, tool chat waiting for the model, tool chat while a sandbox call runs, the correction call, result explanation. After each one: UI usable within the target time, Stop button hidden, busy indicator stopped, history rolled back exactly as before, the pending-target note restored, the next message works.
- Stop, then immediately send a new message, start a search, restore a past run, or switch the analysis target: no overlap with the old request, and no late chunk, tool result or error from it.
- A dead server (connection refused) and a hanging server (accepts, never answers) both produce one clear error and a usable UI.
- Stop during result explanation still leaves the results card available (it is now added right after the search).

## 2. The claim guard was weakened and still has false positives

### What was observed (reproduced with `claim_guard.find_violations`)

The new version only flags a filename when explicit creation words ("saved", "created", ...) come before it. With `written_this_turn = set()` and no such files existing, these fabricated claims are now accepted:

- `Here is the plot: missing.png`
- `missing.png is shown below.`
- `The chart missing.png shows the q-value distribution.`
- `Your table is ready in \`missing.csv\`.`
- `I stored the results in missing.csv.`
- `You can find the saved table in missing.csv.`
- `I previously saved missing.csv.` ("previously" is in `_NON_CLAIM`, so it is skipped, although nothing checks that the file existed earlier)

Still false positives:

- `I couldn't save missing.csv because of an error.` and `I wasn't able to save missing.csv.` (contractions like `couldn't` / `wasn't` are not in the negation list), so an honest failure report gets replaced.
- `I saved the plot to /Users/.../spectrum_1547.png` when `spectrum_1547.png` was really written this turn (absolute paths are compared against relative ones).

This conflicts with the project's main rule: only real files count, never the model's own account.

### User decision

Strict allowlist. Any `.csv` / `.png` / `.jpg` / `.jpeg` filename that appears in the model's final answer (bare, quoted, in backticks, as a path, or inside Markdown link/image syntax) is acceptable only if it is a known file:

1. written by a `run_pandas_code` call this turn (`files_written`), or
2. the analysis file the user selected (trusted application state from `main.py`, not the model's text), or
3. a file that really exists in the current analysis folder: the sandbox work dir / run dir and, for a mirrored folder, the source folder it mirrors. The app checks this on the filesystem.

Every other mentioned filename is a violation.

### Requirements

- Keep the guard deterministic (regex + filesystem checks, no LLM call to judge).
- Pass the trusted context into the guard explicitly: `ToolChatWorker` already has `run_dir` and `read_paths`; add what is needed from `main.py` (for example the selected `analysis_file`). Never derive "known" from the model's own text.
- Filesystem checks must stay inside the allowed roots: resolve relative names against the analysis/work folder, reject `..` traversal and absolute paths outside those roots, and do not follow symlinks out of them (the analysis mirrors are symlink farms created by `working_dir_for`; decide carefully how to treat a mirror link that points to the user's real source file, and document it). Do not scan the whole disk or walk large trees; check only the names that were mentioned.
- Keep the creation-claim check as a second rule on top of the allowlist: a known file that was NOT written this turn must not be described as saved/created/generated/written/exported/stored this turn. A plain reference to it is fine. "I previously saved X" is fine only if X really exists.
- Fix the negation handling for that second rule: contractions (`couldn't`, `wasn't`, `didn't`, `can't`, `won't`, `isn't`, `weren't`, `hasn't`, `haven't`), "was not able to", "unable to", "failed to", "could not". The allowlist rule (unknown filename) still applies, but decide and document how to treat an honest "I couldn't save missing.csv": flagging it would replace a truthful failure report. Prefer not flagging a filename whose only mention is inside a clearly negated save/creation statement, and test it.
- An absolute or `./`-prefixed path to a file written this turn must match it after resolving against `run_dir`. Matching is case-sensitive by default; macOS volumes are usually case-insensitive, so state which policy you chose and test it.
- Keep the existing Markdown-table and Markdown-image rules unchanged.
- Update the correction instruction in `ToolChatWorker._request_correction` only as much as needed so it matches the new rules (e.g. "only name files from this list: …"). Keep the one-correction limit and the code-written fallback message.
- Update the docstrings/comments at the top of `claim_guard.py` so they describe the new behavior honestly (bounded English heuristics plus a filesystem allowlist, not natural-language understanding).

### Test cases (must all be present)

Unknown filename (violation): every fabricated example listed above, plus `Saved: missing.csv`, a Markdown link `[table](missing.csv)`, and an unknown name next to a known one in the same sentence.

Known filename (no violation):
- `I read your file results.csv` where `results.csv` is the selected analysis file;
- a plain reference to an earlier artifact that really exists in the run dir;
- a file written this turn, as a bare name, as `./name` and as an absolute path;
- `I previously saved full_table.csv` where it really exists.

Second rule: a known but not-written-this-turn file described as "saved this turn" (violation); the same file referenced plainly (no violation).

Negations: `I couldn't save missing.csv`, `I wasn't able to save missing.csv`, `Saving missing.csv failed` (behavior as decided and documented).

Paths: `../outside.csv`, an absolute path outside the roots, a symlink pointing outside the roots, two written files with the same basename in different subfolders.

End to end through `ToolChatWorker` with a stubbed model: a fabricated reply triggers exactly one correction; a correct reply triggers none; a second fabrication falls back to the code-written message.

## 3. The tests cannot be run the standard way

### What was observed (reproduced)

- From `desktop_app/`, `python3 -m unittest tests.test_reliability` fails with `ModuleNotFoundError: No module named 'tests.test_reliability'`. Only `QT_QPA_PLATFORM=offscreen PYTHONPATH=src python3 tests/test_reliability.py` works.
- `TEMP_ROOT` in `tests/test_reliability.py` is hard-coded to a session-specific `/private/var/folders/.../opencode` directory, so the suite fails on another machine or after that folder is cleaned.

### Requirements

- Make the suite runnable from `desktop_app/` with the standard library only, with one documented command, preferably `python3 -m unittest discover -s tests -v`. Also keep running the file directly working.
- The test module must set up its own import path to `src/` (relative to the test file, not the current directory) and set `QT_QPA_PLATFORM=offscreen` by default (`os.environ.setdefault`) before importing Qt.
- Use `tempfile` defaults (or a directory derived from `tempfile.gettempdir()`) instead of the hard-coded `TEMP_ROOT`.
- Make sure tests never write into the real app data (`~/Library/Application Support/ProteomicsAssistant`, `settings.ini`, `analysis_target.json`, `workspace/`) or the user's project folder. Check this, for example by comparing modification times or listings before and after a run, and patch `paths` where needed. Note that `ui/main.py` computes `ANALYSIS_STATE_PATH = paths.data_dir() / ...` at import time; find out whether that creates anything and handle it.
- Importing the engines creates `./output_dir`; keep the existing stubbing of `specollate_runner` / `proteorift_runner` and confirm no `output_dir` appears after a run.
- Put the new tests for items 1 and 2 in the same suite (or a second file in `tests/` discovered by the same command).
- `AGENTS.md` (the parent folder's) and `.claude/CLAUDE.md` still say "There's no test suite". Update both consistently with the exact run command. Keep the rest of those files unchanged.

## Working method (required)

1. Before editing, reproduce each of the three problems on the current code and keep the reproduction as a test that fails before the fix and passes after it.
2. For item 1, write down the request lifecycle (who creates the HTTP request, which thread blocks on it, how `cancel()` reaches it, when `finished` is emitted) before choosing a mechanism. For item 2, write a small table of the matching rules before coding.
3. Make small changes. After each one, run `python3 -m compileall -q src scripts run.py` and the whole test suite (not only the new tests). The 29 existing tests must keep passing; do not weaken or delete them to make a change fit. If a change truly requires updating an existing test, explain why in the handoff.
4. Mock only external boundaries (the Ollama HTTP server, search engines, storage). For item 1, use a real local socket server that accepts and never answers, plus one that answers slowly with a valid streamed response, so the real `ollama`/`httpx` code paths are exercised. Do not send requests to a real Ollama unless the user agrees.
5. Avoid sleep-based assertions where possible. Where real time is the point (the Stop target, timeouts), make the limits configurable for tests and assert on an upper bound with clear margins.
6. Review the final diff for edits outside these three items, especially in prompt text, FDR calculations and the sandbox.

## Handoff (in Russian)

1. What changed for each of items 1, 2 and 3, with file paths.
2. The chosen timeout values and why, how Stop now interrupts a request, and the measured time until the UI is usable again.
3. The final claim-guard matching rules (a short table) and the policies you chose for negations, case sensitivity and mirror symlinks.
4. The exact test command, its full result, and confirmation that no real app data or `output_dir` was touched.
5. What was not tested (real Ollama, the frozen app, a real full search) and any remaining risks. Do not claim the absence of all possible bugs.
