# Proteomics Assistant — Project Documentation (2026-10-17)

This is a full, from-the-code description of the app as it exists today, in
`desktop_app/python_codes/`. It supersedes the narrative parts of the
2026-10-04 and 2026-10-13 docs (file layout, prompts, and the sandbox did not
exist yet when those were written) but does not repeat their session-by-session
history — see those files if you want the story of how a given piece came to be.

## 1. What this app is

A macOS desktop chat app (PyQt6) that runs two peptide-spectrum search engines
locally and lets a local LLM explain the results and poke at the data
afterwards. The one rule that shapes almost every file in this project:

> **The LLM never does real work. It only classifies intent and explains
> numbers that deterministic Python already computed.**

Concretely:
- It does not decide *how* a search runs — `router.py` only picks which of
  three buckets a message falls into (chat / specollate / proteorift); the
  actual search is `specollate_runner.py` / `proteorift_runner.py`, fixed code.
- It does not compute FDR/q-values itself — `percolator_runner.py` runs the
  real Crux/Percolator binary and parses its output; the LLM is only ever
  shown the resulting JSON summary to put into English.
- When it does write code (the pandas/matplotlib analysis feature), that code
  runs in an isolated subprocess and its *literal* stdout/files are what the
  user sees — the model's own prose summary of what happened is never trusted
  as the source of truth (see §6).

The model is `qwen2.5:14b-instruct`, served by a local Ollama instance the app
manages itself (`ollama_manager.py`) so the end user never installs Ollama by
hand.

## 2. Entry points

- **`app_launcher.py`** — the real entry point, and the one the packaged
  `.app` uses (`ProteomicsAssistant.spec` points `Analysis` at it). Order of
  operations matters a lot here:
  1. First thing in the file, before any Qt/Ollama import: if invoked as
     `app_launcher.py --run-sandbox-script <path>`, it just `exec()`s that
     script and exits. This lets a frozen binary (which has no normal "run
     this .py file" mode) double as a throwaway interpreter for the code
     sandbox. See §6.
  2. Sets up logging to `~/Library/Logs/ProteomicsAssistant/app.log` and a
     global `sys.excepthook`, so a packaged windowed app (no visible
     terminal) still leaves a trail if startup fails.
  3. If frozen, `chdir`s to `~/Library/Application Support/ProteomicsAssistant`
     — a Finder launch starts in `/` (read-only), and some dependencies
     (ProteoRift) do `os.mkdir(...)` relative to cwd at import time. This was
     a real, reproduced crash before the fix.
  4. Shows `SetupWindow` (installs/starts Ollama, pulls the model, checks
     Crux and ProteoRift weights), then opens `main.MainWindow` only once
     that succeeds.
- **`main.py`** — also runnable directly (`python3 main.py`), and has its own
  `if __name__ == "__main__"`. In dev mode this is fine and equivalent for
  testing chat/search/analysis: the sandbox's frozen-vs-dev branch
  (`code_sandbox.py`) only changes behavior when `sys.frozen` is true, which
  it never is under a plain `python3` interpreter. The setup window and the
  `--run-sandbox-script` interception are the only things `main.py` skips
  when launched directly — harmless for manual testing since Ollama is
  presumably already running in dev.

## 3. First-run setup (`setup_window.py`, `ollama_manager.py`, `crux_manager.py`)

`SetupWindow` runs `SetupWorker` (a `QThread`) through four steps, shown with
a progress bar:

1. **Ollama server** — `ollama_manager.ensure_server_running()`: reuses an
   already-running server on `127.0.0.1:11434` if there is one; otherwise
   starts either the bundled binary (`resources/ollama_bin/ollama` inside the
   frozen app) or one found on `PATH`, and polls until it answers (30s
   timeout). `stop_server()` is wired to `QApplication.aboutToQuit`, and only
   actually stops a server this process itself started.
2. **Model pull** — `ollama_manager.pull_model_with_progress()` streams
   `ollama.Client.pull()` progress into the UI (completed/total bytes,
   clamped so a resumed download can't show >100%).
3. **Crux** — `crux_manager.ensure_crux()`: looks for `CRUX_BIN` env var, then
   a previous own-install, then `PATH`; if none runs successfully, downloads
   the official **x86_64** build of Crux 4.3.2 (the arm64 build segfaults
   inside Percolator) into Application Support and wraps it in a `arch
   -x86_64` launcher script so it runs under Rosetta 2 on Apple Silicon. A
   failure here is caught and shown as a warning, not fatal — chat and search
   still work, only the FDR step would later report itself unavailable.
   Downloads that must match a pinned SHA-256 (the Crux archive and the
   private Ollama copy) go through **`verified_download.py`**
   (`download()` raises `ChecksumMismatch`; each caller turns it into its own
   user-facing error message).
4. **ProteoRift weights** — `proteorift_runner.ensure_proteorift_weights()`
   pre-downloads its two model weight files. Also non-fatal if it fails.

## 4. Chat and routing (`router.py`, `ollama_client.py`, `main.py`)

Every user message goes through `MainWindow._on_send_clicked()` →
`router.classify_search_intent()`, a single non-streamed Ollama call with
`ROUTER_SYSTEM_PROMPT` that replies with exactly one word: `CHAT`,
`SPECOLLATE`, or `PROTEORIFT`. `_parse_intent()` defaults to `chat` for
anything it doesn't recognize — ambiguity never accidentally launches a
search. The prompt (`ollama_client.py`) explicitly carves out the case that
caused real misclassifications during testing: naming a tool ("what is
ProteoRift?") or asking to look something up *within already-existing
results* ("find peptide X", "how many rows have q<0.01") must route to CHAT,
not to a new search, even though the wording sounds search-like.

Depending on the classified intent, `_on_router_result()`:
- **specollate/proteorift** → shows an `UploadCard` (two file slots + a "run
  with sample data" fallback) and waits for the user to act on it. Engine
  state is two context keys: `pending_engine` (a card is open, waiting for
  files) and `running_engine` (that engine's search is running). A second run
  request for the *same* engine, or any run request while a search is
  running, only gets "Waiting for files in the card above…". A request for the
  *other* engine while the card is still waiting switches: the old card is
  greyed out (`setEnabled(False)`, so it can no longer start anything), a
  "Closed the X card above — switching to Y." note is shown, and a new card
  opens.
- **chat** → builds a `messages` list = `[system_prompt, *self.history]` and
  picks one of two system prompts:
  - If a run's results are available to analyze (see §6), appends
    `ANALYSIS_ADDENDUM_BASE` plus either the one specific file the user
    pointed at, or the generic two-default-files note
    (`ANALYSIS_DEFAULT_FILES`) — **never both**, because they used to
    contradict each other (see the comment at `main.py` around line 311-324
    and §9).
  - Otherwise, plain `CHAT_SYSTEM_PROMPT` + `TOOLS_GLOSSARY`, no tools
    offered; `StreamChatWorker` streams the reply token by token.

`TOOLS_GLOSSARY` in `ollama_client.py` is the single source of truth for what
the model is allowed to claim about SpeCollate/ProteoRift (both from PCDS Lab
at FIU, same research group, no comparative accuracy claims, etc.) — this
exists because the model otherwise invented or conflated facts about the two
tools in earlier testing.

## 5. Running a search (`specollate_runner.py`, `proteorift_runner.py`)

Both runners share the same contract and most of their machinery, which
lives in **`search_common.py`** (`pick_device`, `_stage_single_file`,
`_run_with_mps_fallback`, `check_extensions`, `empty_result`,
`build_result(pins)`). `specollate_runner.py` still re-exports `pick_device`
for `main.py`; `proteorift_runner.py` imports from `search_common` directly.

- **File staging**: the user picks one `.mgf` and one `.fasta`/peptide file,
  but both underlying libraries expect a *directory* to glob — so each file
  is copied into its own fresh temp directory (`_stage_single_file`) before
  the search runs, cleaned up in a `finally`. This guarantees a search only
  ever sees exactly the one file the user picked, never stale siblings.
- **Device selection**: `pick_device()` (in `search_common.py`) prefers `mps`
  (Apple GPU), then `cuda`, then `cpu`.
- **MPS capacity fallback**: `_run_with_mps_fallback()` catches the specific
  `RuntimeError` text Metal raises when a single tensor exceeds its max
  buffer length (large spectra/peptide sets), and retries once on CPU rather
  than failing the whole run. ProteoRift's larger GPU footprint makes it more
  likely to need this than SpeCollate.
- **Per-run folder**: every run gets its own
  `~/Downloads/{specollate_test,proteorift_test}/runs/<timestamp>/` folder, so
  nothing is ever overwritten and old runs stay inspectable.
- **Result contract**: both return the same JSON-shaped dict —
  `success, device, execution_time (MM:SS), output_dir, generated_files,
  sample_data_used, error?, note? (MPS fallback), fdr_analysis?` (SpeCollate
  also adds `search_params`). A failure before the run folder exists (wrong
  extension, ProteoRift not installed) returns `output_dir: ""` for both
  engines. If `target.pin`/`decoy.pin` exist (SpeCollate: both files in the
  run folder; ProteoRift: the paths its search returned, passed to
  `build_result` as `pins`), `percolator_runner.run_percolator()` runs
  automatically and its summary is both embedded in the result and written to
  `fdr_summary.json` inside the run folder (even on failure, so the file
  documents what went wrong).
- **SpeCollate-specific**: `specollate_patch.py` is applied before every
  search (`specollate_patch.apply()`) — three monkey-patches on the
  third-party `specollate` package (not vendored/forked, patched live) that
  fix real memory blow-ups: eager-loading every spectrum `.npy` into RAM,
  `torch.cat`-accumulating embeddings with O(n²) copies, and re-parsing the
  same FASTA file twice per search. Also exposes
  `estimate_runtime_bucket()` — a frankly unscientific small/medium/large/very
  large bucket based on `spectra_count * peptide_count`, explicitly documented
  as a guess, not a timing model.
- **ProteoRift-specific**: optional dependency — if `import proteorift` fails,
  every call returns a clean `{"success": False, "error": ...}` instead of
  crashing the app. As of ProteoRift 1.2.3 it supports `device=` natively, so
  the CPU-only workaround (`proteorift_patch.py`) that used to be needed was
  deleted once that shipped (see git history, not this tree).

Live progress (tqdm bars, crux's own stdout) is captured and mirrored into the
chat via `output_capture.run_captured()` — it redirects fds 1/2 through a pipe
read by a background thread, which both restores the original terminal output
(so dev-mode `python3 main.py` still shows it in VS Code) and emits
`LogStream.line_written` for `widgets.OutputLogCard` to render live in the
chat. This works at the fd level, so subprocess output (crux) is captured too,
not just Python's own `print()`.

## 6. FDR analysis (`percolator_runner.py`)

`run_percolator(target_pin, decoy_pin, output_dir)` shells out to
`crux percolator` and then parses the two resulting PSM files
(`percolator.target.psms.txt` / `percolator.decoy.psms.txt`) by column *name*
(`csv.DictReader`), not position. It computes, deterministically in Python:

- A `fdr_table` at three thresholds (0.01/0.05/0.10), reporting at the
  strictest one that has any passing PSMs, with a `threshold_note` when it
  had to fall back to a looser level or found nothing at all.
- `confident_target_ids` / `unique_peptides` / `unique_proteins` /
  `top_proteins` (top 15 by PSM count) / peptide length stats, all computed
  only from PSMs at or below the reported threshold.
- `score_distribution` (mean/median/min/max) for target vs. decoy scores — if
  these are close, that alone explains a low confident count on real data,
  and the prompt tells the model to say so diagnostically, not alarmingly.

Every failure path (missing crux binary, a crash — reported by signal name if
the process was killed, e.g. SIGSEGV, not just a bare exit code — or
unreadable output) returns `{"available": False, "error": ...}` rather than
raising, so a failed FDR step never takes down the rest of the result.

`PERCOLATOR_GLOSSARY` and `RESULT_EXPLAIN_SYSTEM_PROMPT` (also in this file)
are the facts and rules the model is given to turn this JSON into English —
most importantly: never confuse a PSM count with an identification count,
never call the Percolator SVM score "SNAP", and explicitly: a q-value
threshold with zero passing PSMs is a **valid result**, not a tool failure
(`_RELIABILITY_NOTE` in `ollama_client.py` repeats this for the general case).

## 7. The code sandbox — LLM-written analysis (newest major feature)

This is the feature that lets the model write and run its own Python against
a run's result files, instead of only being told numbers to repeat. Three
files cooperate:

### `code_sandbox.py` — where the code actually runs

`run_code(code, run_dir, timeout=30)`:
1. Validates `code` is a string (a tool-calling model occasionally emits a
   non-string argument; this must come back as an ordinary tool error, not a
   Python exception) and that `run_dir` exists.
2. Strips a ` ```python ` fence if the model wrapped the code in one out of
   habit.
3. **Static safety check** (`_check_imports`, via `ast.parse` + `ast.walk`,
   not string matching):
   - Only an explicit allowlist may be imported: `pandas, numpy, json, math,
     statistics, re, collections, itertools, ast, datetime, functools, heapq,
     bisect, decimal, fractions, textwrap, string, random, matplotlib`. All of
     these are pure computation/parsing/plotting — none can reach the
     filesystem outside `cwd`, the network, or another process.
   - `__import__`, `eval`, `exec`, `compile` are rejected outright as call
     names, because `ast.walk` only sees `Import`/`ImportFrom` nodes — a bare
     `__import__("os")` call is invisible to the allowlist check otherwise.
     This was proven exploitable before the fix (confirmed: it successfully
     ran `os.listdir(".")`).
   - Before raising, a syntax error is first retried through
     `_autofix_bare_escapes()` — Qwen2.5 reproducibly emits a literal
     backslash+letter (`\t`, `\n`, `\r`) *outside* any string literal, either
     meaning a literal tab (fixed to a quoted `"\t"`) or a statement separator
     (fixed to a real newline). A character-by-character quote-state scan is
     used rather than regex, because a naive regex can't tell `\t` used as a
     separator from the same two characters legitimately sitting inside a
     string like `"it's \t a trap"`.
4. Writes the code into a small runner template that wraps it in
   `try/except` so an uncaught exception comes back as readable text
   (`SANDBOX_ERROR` + traceback on stderr) instead of a raw crash.
5. Runs it as a **separate subprocess** (`[sys.executable, script_path]` in
   dev; `[sys.executable, "--run-sandbox-script", script_path]` when frozen,
   intercepted at the top of `app_launcher.py`), with:
   - `cwd=run_dir` — so the model's relative paths (`"percolator/..."`,
     `"chart.png"`) naturally land in that run's own folder. This is **not**
     a jail against a deliberately crafted absolute path (`open("/etc/x")`
     would still work) — the sandbox's stated threat model is an
     honestly-cooperative but fallible model, not a malicious one.
   - `env={**os.environ, "MPLBACKEND": "Agg"}` — forces matplotlib's
     non-interactive, file-only backend *before Python even starts*. Proven
     necessary by direct test: without this, a model-written `plt.show()`
     hangs the subprocess forever (no display attached); with it, the same
     call just prints a harmless warning and returns. Using an env var rather
     than injecting a `matplotlib.use("Agg")` line means it's in effect no
     matter what order the generated code imports things in.
   - `timeout=30` (raised from 20s once matplotlib was allowed — its first
     import in a fresh process can spend a few extra seconds building a font
     cache).
6. Diffs the file listing before/after to report `files_written`, and if
   `ok=True` but stdout is empty, attaches a `result["note"]` warning that
   nothing was printed — this exists because the model was caught, live,
   inventing a plausible-looking row/number count when its own code had
   produced genuinely empty output (e.g. a bare `len(df)` with no `print`).

### `ollama_client.py` — what the model is told it can do

`ANALYSIS_ADDENDUM_BASE` (always included once a run_dir is active) covers:
the allowed-imports list; that each tool call is a **fresh process** (no
variables persist between calls — every call must be self-contained from
reading the file(s) again); to never guess a column name, print
`df.columns.tolist()` first if unsure; to prefer `pd.read_table` over
`pd.read_csv(..., sep="\t")` (avoids an escaping mistake entirely); to always
read real files, never hand-type a DataFrame from "memory"; to never present
unexecuted code or invented numbers as if they were a real result; the
empty-stdout-means-nothing-happened rule; that this is a plain script, not a
notebook (no `IPython`/`display()`); that any DataFrame-shaped result must
also be saved with `to_csv(..., index=False)` so it renders as a real table,
not just printed text; and the matplotlib rules — `plt.show()` does nothing
here, always `plt.savefig("name.png")` + `plt.close()`, with a worked example
showing a histogram of q-values saved at a sensible `figsize`/`dpi`.

`ANALYSIS_DEFAULT_FILES` (only appended when the user has *not* pointed at one
specific file) just names the two files that matter by default:
`percolator/percolator.target.peptides.txt` (with its real column names) and
`fdr_summary.json`. Deliberately kept simple — a more "clever" version that
picked which file to recommend based on the question's apparent intent was
tried and explicitly reverted; do not reintroduce that without new approval.

`PANDAS_TOOL` is the one tool schema offered: `run_pandas_code(code: str)`.

### `workers.py` / `widgets.py` / `main.py` — the round-trip and what's shown

`ToolChatWorker` (a `QThread`) runs up to `MAX_TOOL_ROUNDS = 3` rounds of:
call the model with the tool offered → if it answered in plain text, done →
if it called the tool, actually run that code through `code_sandbox.run_code`,
emit `tool_ran(code, result, run_dir)` so the UI can show it immediately, and
feed the raw JSON result back as a `{"role": "tool", ...}` message for the
next round. If all rounds are exhausted having used a tool, one final
*tools-disabled* `chat_once()` call is forced, preceded by a system message
that explicitly forbids fabricating a result and demands a plain "it didn't
work" if every attempt failed. `status_changed(str)` is emitted right before
each model call (`"Thinking"`) and right before each sandbox execution
(`"Writing code"`) — wired in `main.py` straight to `self.busy_indicator.start`
— so the busy indicator actually reflects which phase is happening, rather
than saying "Thinking" the whole time regardless of what's really going on.

`finished_ok` carries `(final_text, history_additions)`: `history_additions`
is every assistant/tool message generated *this turn*, which `main.py`
(`_on_chat_finished`) folds into `self.history`. This is what gives the model
memory of its own past code and output across separate questions in the same
session — without it, every new question started from zero knowledge of what
was already tried, and the model would re-discover the same mistakes (e.g.
wrong column names) turn after turn. Confirmed working live: after guessing a
wrong column name once, a later question in the same session correctly
reused the real name it had already printed for itself earlier.

`AnalysisCard` (`widgets.py`) is the ground truth the user actually sees for
each tool call — code, raw stdout/error, and the `files_written` list — shown
independently of whatever prose the model wrote, because that prose alone
proved unreliable in testing (wrong language, vague non-answers). If a
`.csv` was written, it's read directly off disk with `csv.reader` and
rendered as a real `QTableWidget` (capped at 50 rows), explicitly styled with
dark text on a white background (an earlier version was invisible white-on-
white). If a `.png`/`.jpg` was written, it's rendered the same way via
`QPixmap` (capped at 480px wide). Both can appear in the same card if one call
produced both.

### Manually pointing the chat at a file/folder (`main.py`)

`_on_pick_analysis_folder` / `_on_pick_analysis_file` let the user override
"the last search's results" with any folder or specific `.txt`/`.csv` file.
This is persisted to
`~/Library/Application Support/ProteomicsAssistant/analysis_target.json`
(`_save_analysis_target` / `_load_analysis_target`) so it survives an app
restart — re-validated on load (ignored if the path no longer exists, rather
than pointing the model at a dead path). Picking a *file* shows its **full**
path in the confirmation (many runs share the same filename, differing only
by timestamp in the path) and immediately flags a 0-byte file rather than
letting the model discover it several turns later as a confusing "No columns
to parse" error. The confirmation bubble always appears, even if the user had
already typed a question before picking the file — in that case the question
is sent right after, as one action. A fresh completed search clears both the
in-memory and on-disk override, since a new run should take priority.

## 8. UI widget inventory (`widgets.py`)

- `BusyIndicator` — animated "⏳ {text}..." label; `start(text)`/`stop()`.
- `ChatBubble` — role-colored bubble (user/assistant/system/error), selectable text.
- `UploadCard` — two file slots + "Run search" + "run with sample data instead".
- `ResultsFolderCard` — lists a finished run's files with sizes and a "Show in Finder" button.
- `OutputLogCard` — collapsible live terminal-style view (dark background, monospace), handles tqdm-style `\r` progress lines by overwriting the last line instead of spamming new ones.
- `AnalysisCard` — described in §7.

## 9. Packaging (`ProteomicsAssistant.spec`)

Currently a **`--onefile`**-equivalent single `EXE`/`BUNDLE` (no separate
`COLLECT` step), built with `collect_all()` for `specollate`, `torch`,
`huggingface_hub`, `ollama`, `proteorift`, and now `matplotlib` (added for the
chart feature; not yet verified by an actual rebuild — see §10). `PyQt5`,
`PySide2`, `PySide6`, `nltk` are excluded. `upx=True` compresses the binary.

Known, discussed-but-not-yet-acted-on cost of this choice: on every launch,
the onefile bootloader extracts its compressed internal archive into a fresh
temp directory before anything runs — measured at roughly 17-20 seconds in
this app's case — and the *code sandbox* subprocess calls re-invoke this same
binary (`app_launcher.py --run-sandbox-script ...`), so in the packaged app
each LLM-written-code call pays a similar extraction cost again, not just
app startup. `--onedir` (files on disk uncompressed, run in place) was
discussed as the safer first fix — it trades a one-time larger on-disk
footprint (uncompressed vs. compressed data, though most of this app's bulk
is already-compiled native libraries that don't compress well either way, so
the size difference is expected to be modest, not measured) for zero
per-launch and per-sandbox-call extraction cost. **Not implemented** — the
`.spec` still builds a single-file bundle. A persistent background Python
worker process (avoiding repeated subprocess/interpreter startup entirely)
was also raised as a bigger, riskier alternative and explicitly deferred.

## 10. Current status / what's pending

- Everything described in §7 (matplotlib support, table/image rendering,
  cross-turn tool memory, manual file/folder targeting with persistence,
  "Thinking"/"Writing code" status) is implemented and has been exercised in
  dev mode (`python3 main.py` / `python3 app_launcher.py`), including a direct
  terminal reproduction proving the `MPLBACKEND=Agg` fix is load-bearing (a
  model-written `plt.show()` hangs forever without it).
- The `.app` has **not** been rebuilt with any of this. The user is
  deliberately testing in dev mode first; `collect_all('matplotlib')` is in
  the `.spec` ready for when a rebuild is requested, but is unverified until
  that actually happens.
- `--onedir` migration: discussed at length, not started.
- Persistent background worker process: proposed, explicitly deferred.
