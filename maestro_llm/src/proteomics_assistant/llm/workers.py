"""Background QThread workers so Ollama calls and SpeCollate runs never block the UI."""

import json
import os
import re
from copy import deepcopy

from PyQt6.QtCore import QThread, pyqtSignal

from proteomics_assistant.sandbox import claim_guard
from proteomics_assistant.sandbox import code_sandbox
from proteomics_assistant.llm.ollama_client import PANDAS_TOOL, CancelToken, chat_once, chat_with_tools, stream_chat

# Start of the note main.py prepends to a user message when a new analysis target is attached
# ("[I just attached a new analysis target: <path> ...]"). ToolChatWorker strips it again.
ATTACHMENT_NOTE_PREFIX = "[I just attached a new analysis target:"


class CancellableMixin:
    """Stop for a worker. cancel() sets the flag the worker checks between steps (it then goes
    quiet and emits nothing more) and aborts its in-flight Ollama request through the
    CancelToken passed as should_stop, and a sandbox run through the same token, so the
    thread returns within about a second instead of when the model would have answered."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cancelled = False
        self._cancel_token = CancelToken()

    def cancel(self) -> None:
        self._cancelled = True
        self._cancel_token.cancel()

    @property
    def cancelled(self) -> bool:
        return self._cancelled


class CallableWorker(CancellableMixin, QThread):
    """Runs an arbitrary blocking callable off the UI thread."""

    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, fn, *args, pass_should_stop: bool = False, **kwargs):
        """pass_should_stop: also call fn with should_stop=<this worker's CancelToken>, so an
        Ollama request inside fn can be aborted by Stop (see ollama_client.CancelToken)."""
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        if pass_should_stop:
            self.kwargs["should_stop"] = self._cancel_token

    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            if not self.cancelled:
                self.failed.emit(str(exc))
            return
        if not self.cancelled:
            self.finished_ok.emit(result)


class StreamChatWorker(CancellableMixin, QThread):
    """Streams a chat completion chunk by chunk."""

    chunk_received = pyqtSignal(str)
    finished_ok = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, messages: list[dict]):
        super().__init__()
        self.messages = messages

    def run(self) -> None:
        pieces: list[str] = []
        stream = stream_chat(self.messages, should_stop=self._cancel_token)
        try:
            for piece in stream:
                if self.cancelled:
                    # Closing the stream drops the HTTP connection, which makes Ollama stop
                    # generating instead of finishing the reply nobody will read.
                    stream.close()
                    return
                pieces.append(piece)
                self.chunk_received.emit(piece)
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI (main.py words it)
            if not self.cancelled:
                self.failed.emit(str(exc))
            return
        if not self.cancelled:
            self.finished_ok.emit("".join(pieces))


class ToolChatWorker(CancellableMixin, QThread):
    """Chat turn where the model may call run_pandas_code against one run's results folder.

    Not streamed: the model may need several tool round-trips before it has an answer, so
    there is nothing useful to show token-by-token until that is done. Each executed tool
    call is reported via tool_ran, so the chat always shows the real code and its real
    output - never only the model's prose summary of it (the model's summary alone proved
    unreliable in testing: wrong language sometimes, occasional vague non-answers).

    finished_ok carries (final_text, history_additions): history_additions is every
    assistant/tool message generated this turn (the actual code tried and its actual result),
    for main.py to fold into the persistent chat history. Without this, each new question
    started from zero knowledge of what code was already tried and whether it worked - the
    model re-discovered the same mistakes turn after turn instead of building on its own past
    attempts, which is exactly the "memory of its own past code" this was built to fix.
    """

    tool_ran = pyqtSignal(str, dict, str)  # code, sandbox result dict, run_dir
    status_changed = pyqtSignal(str)  # short busy-indicator text for the UI
    finished_ok = pyqtSignal(str, list)  # final_text, history_additions
    failed = pyqtSignal(str)

    MAX_TOOL_ROUNDS = 3

    # Matches a scan number (2-6 bare digits) or the literal word TITLE - just enough to tell
    # whether the user named a specific spectrum anywhere in this conversation. Deliberately
    # simple pattern matching, not NLU - see require_explicit_selection's docstring for why a
    # precise understanding of the request is not what this check is for.
    _SCAN_OR_TITLE_REFERENCE = re.compile(r"\bTITLE\b|\b\d{2,6}\b", re.IGNORECASE)

    # main.py prepends "[I just attached a new analysis target: <path>...]" to a user message;
    # digits in that path must not count as the user naming a scan.
    _ATTACHMENT_NOTE = re.compile(rf"^{re.escape(ATTACHMENT_NOTE_PREFIX)}.*?\]\n\n", re.DOTALL)

    _PROMISE = re.compile(
        r"\b(let me|let's|let us|i will|i'll|i am going to|i'm going to)\b[^.]*\b(try|use|call|run|proceed|"
        r"attempt|retrieve|get|read|find|locate|check|plot|draw|look)\b",
        re.IGNORECASE,
    )
    _USER_OFFER = re.compile(r"\blet me know\b|\bif you\b|\bwould you\b|\bfeel free\b", re.IGNORECASE)
    _PROMISE_NUDGE = (
        "You said what you would do next, but did not do it. Do it now: call run_pandas_code with that "
        "code. If you cannot, answer the user plainly with what the real tool results above show."
    )

    def __init__(
        self,
        messages: list[dict],
        run_dir: str,
        require_explicit_selection: bool = False,
        read_paths: list[str] | None = None,
        analysis_file: str | None = None,
        code_prelude: str = "",
    ):
        super().__init__()
        self.messages = deepcopy(messages)
        self.run_dir = run_dir
        # App-written source run before every tool call's code (read_spectra for an .mgf).
        self.code_prelude = code_prelude
        # Extra paths outside the workspace the sandbox may read (never write): the user's
        # analyzed file/folder, which the run_dir mirror only links to.
        self.read_paths = list(read_paths or [])
        # Absolute path of the file the user selected (main.py's state, not the model's text):
        # claim_guard accepts a mention of it as a known file.
        self.analysis_file = analysis_file
        # Set by main.py when the active file is a raw .mgf: a code-level gate, not just a
        # prompt instruction, that no run_pandas_code call executes against it until some user
        # message in this conversation has actually named a scan number or TITLE. Prompt-only
        # compliance proved unreliable elsewhere in this app (tables, fabricated file claims),
        # so this is enforced here rather than only asked for in ollama_client's MGF_ADDENDUM.
        self.require_explicit_selection = require_explicit_selection

    def run(self) -> None:
        messages = self.messages
        start_len = len(messages)  # everything appended from here on is new this turn
        tools = [PANDAS_TOOL]
        used_tool = False
        written_this_turn: set[str] = set()  # every real files_written across all rounds this turn
        nudge: list[dict] = []  # sent with the next request only, never kept in history
        nudged = False
        rounds_left = self.MAX_TOOL_ROUNDS
        try:
            while rounds_left > 0:
                rounds_left -= 1
                # Waiting on the model itself - deciding whether to answer in text or call the
                # tool, or (on a later round) reading the previous tool result to decide what's
                # next. One non-streamed call, so we only learn which it was once it returns.
                self.status_changed.emit("Thinking")
                msg = chat_with_tools(messages + nudge, tools, should_stop=self._cancel_token)
                nudge = []
                if self.cancelled:
                    return
                tool_calls = msg.tool_calls or []
                if not tool_calls:
                    text = msg.content or ""
                    if not nudged and self._is_unfinished_promise(text):
                        # Seen live with qwen3:14b: after a failed attempt it ended the turn with
                        # "Let me try a different approach..." and never ran it. One extra round,
                        # once per turn, so this cannot loop.
                        nudged = True
                        rounds_left += 1
                        nudge = [{"role": "assistant", "content": text},
                                 {"role": "system", "content": self._PROMISE_NUDGE}]
                        continue
                    self._finalize(text, messages, written_this_turn, start_len)
                    return

                if self.require_explicit_selection and not self._has_explicit_selection(messages):
                    # Refuse deterministically, before any code runs: the model tried to call
                    # the tool anyway, but no user message in this conversation has named a
                    # scan/TITLE yet. No LLM call needed for this reply - it's always the same.
                    self.finished_ok.emit(
                        "Which spectra would you like me to draw? Please give me specific scan "
                        "number(s) or TITLE value(s) from the file, and I'll plot exactly those.",
                        messages[start_len:],
                    )
                    return

                used_tool = True
                messages.append({"role": "assistant", "content": msg.content or "", "tool_calls": tool_calls})
                for call in tool_calls:
                    if self.cancelled:
                        return
                    code = call.function.arguments.get("code", "")
                    self.status_changed.emit("Writing code")
                    result = code_sandbox.run_code(
                        code, self.run_dir, read_paths=self.read_paths, should_stop=self._cancel_token,
                        prelude=self.code_prelude,
                    )
                    if self.cancelled:
                        return
                    written_this_turn.update(result.get("files_written") or [])
                    self.tool_ran.emit(code if isinstance(code, str) else str(code), result, self.run_dir)
                    messages.append({"role": "tool", "content": json.dumps(result)})

            # Ran out of rounds: force one plain completion (no tools offered) so the reply
            # is guaranteed to be real text, not another tool call or a dropped turn.
            summary_messages = list(messages)
            if used_tool:
                summary_messages.append(
                    {
                        "role": "system",
                        "content": (
                            "Stop calling tools now. Summarize what actually happened for the user, in English. "
                            "Use ONLY the real tool results above - every attempt's ok/error/stdout is right there. "
                            "Do not write a Python code block as if it were about to run, and do not show any table, "
                            "number, or row of data that did not come from a successful tool result. If every "
                            "attempt failed, say plainly that the analysis did not succeed and give the real error "
                            "from the last attempt - do not invent a plausible-looking result instead."
                        ),
                    }
                )
            if self.cancelled:
                return
            self.status_changed.emit("Thinking")
            self._finalize(
                chat_once(summary_messages, should_stop=self._cancel_token), messages, written_this_turn, start_len
            )
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI (main.py words it)
            if not self.cancelled:
                self.failed.emit(str(exc))

    @classmethod
    def _is_unfinished_promise(cls, text: str) -> bool:
        """True if one of the reply's last two sentences announces a next step ("Let me try...",
        "I will use...") instead of doing it. Offers to the user ("Let me know if...", "If you
        want, I will...") and questions do not count."""
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
        return any(
            not s.endswith("?") and not cls._USER_OFFER.search(s) and cls._PROMISE.search(s)
            for s in sentences[-2:]
        )

    def _has_explicit_selection(self, messages: list[dict]) -> bool:
        """True if any user message so far names a scan number or TITLE. Not an understanding
        of the request - just a cheap, reliable enough signal that the user, not the model,
        picked specific spectra. A false positive here (an unrelated number) only means the
        gate is skipped when it technically could still ask - never the dangerous direction.
        """
        return any(
            m.get("role") == "user"
            and self._SCAN_OR_TITLE_REFERENCE.search(self._ATTACHMENT_NOTE.sub("", m.get("content") or ""))
            for m in messages
        )

    def _finalize(self, text: str, messages: list[dict], written_this_turn: set[str], start_len: int) -> None:
        """Deterministic backstop, independent of prompt wording: check `text` against the
        real files this turn's tool calls actually wrote (claim_guard - regex only, no LLM),
        before it ever reaches the user. Catches the model claiming a table/file/image that
        was never really produced, which the early-return path above used to skip entirely.
        """
        if self.cancelled:
            return
        violations = claim_guard.find_violations(text, written_this_turn, self._known_files())
        if violations:
            text = self._request_correction(messages, text, violations, written_this_turn)
        if not self.cancelled:
            self.finished_ok.emit(text, messages[start_len:])

    def _request_correction(
        self, messages: list[dict], draft_text: str, violations: list[str], written_this_turn: set[str]
    ) -> str:
        """One corrective round-trip, tools disabled. If the model fabricates again even
        after being told exactly what was wrong and what the real file list is, do not give
        it a third try - fall back to a plain, code-written fact statement instead, so a
        fabrication can never reach the user no matter how the model responds.
        """
        files_note = ", ".join(sorted(written_this_turn)) if written_this_turn else "(nothing was saved this turn)"
        selected = self.analysis_file and os.path.basename(self.analysis_file)
        selected_note = f" The user's selected file is: {selected}." if selected else ""
        correction_messages = [
            *messages,
            {"role": "assistant", "content": draft_text},
            {
                "role": "system",
                "content": (
                    "Your last answer has a real problem: " + "; ".join(violations) + ". The only files "
                    f"actually saved this turn are: {files_note}.{selected_note} Rewrite your answer as a short, "
                    "plain-language sentence or two - no markdown table, no markdown image or link "
                    "syntax. Only claim a file was saved or created THIS turn if it is in that exact list. "
                    "Only name files from that list, the selected file, or files that really exist in the "
                    "analysis folder, without claiming those were newly saved."
                ),
            },
        ]
        corrected = chat_once(correction_messages, should_stop=self._cancel_token)
        if claim_guard.find_violations(corrected, written_this_turn, self._known_files()):
            return f"Files actually saved this turn: {files_note}."
        return corrected

    def _known_files(self) -> claim_guard.KnownFiles:
        return claim_guard.KnownFiles(
            work_dir=self.run_dir, analysis_file=self.analysis_file, source_paths=self.read_paths
        )
