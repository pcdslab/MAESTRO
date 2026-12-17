"""Deterministic check of the model's final analysis answer against real files - a code-level
backstop for what the prompt alone could not fully prevent: the model naming a table or image
that no real tool call produced. Regex plus a few filesystem checks, no LLM involved.

Rule 1 (allowlist): every .csv/.png/.jpg/.jpeg name in the answer (bare, quoted, in backticks,
as a path, or inside Markdown link/image syntax) must be a known file:
  - written by a run_pandas_code call this turn (files_written), or
  - the analysis file the user selected (trusted app state, never the model's text), or
  - a file that really exists in the sandbox work folder or in the source folder/file it mirrors.
The one exception is a name whose every mention sits inside a clearly negated save/creation
statement ("I couldn't save x.csv", "Saving x.csv failed"): flagging it would replace an
honest failure report, and it claims no file.
Rule 2: a known file that was not written this turn must not be described as saved, created,
generated, written, exported or stored this turn. A plain reference is fine.

The wording checks are bounded English heuristics, not natural-language understanding.
"""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from proteomics_assistant.core.real_paths import abs_and_real_paths

# 2+ lines of "| ... | ... |" (a markdown table, including its header-separator row) typed
# directly in the model's own answer text - the real table is already a rendered widget;
# retyping it is always wrong, whether or not the retyped numbers happen to be accurate.
_PIPE_ROW = re.compile(r"^[ \t]*\|.*\|[ \t]*$", re.MULTILINE)
_MIN_TABLE_ROWS = 2

# Markdown image syntax: ![alt](target). This chat's bubble is a plain QLabel - it never
# renders markdown, images included - so this is always wrong to write, even when the
# target file genuinely was saved: the real image is already shown as its own widget below
# the message, and the markdown form only ever shows up as broken literal text instead.
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")

# Plain prose as well as quoted paths and Markdown link targets. Spaces/punctuation in a path
# require quotes/backticks.
_FILENAME_MENTION = re.compile(
    r"[`\"'](?P<quoted>[^`\"'\n]+\.(?:csv|png|jpe?g))[`\"']"
    r"|(?P<bare>(?:/|\./|\.\./)?[\w][\w./\-]*\.(?:csv|png|jpe?g))\b", re.IGNORECASE
)
_CREATION = re.compile(
    r"\b(?:sav(?:e|ed|es|ing)|creat(?:e|ed|es|ing)|generat(?:e|ed|es|ing)|wr(?:ote|itten|ite|ites|iting)|"
    r"export(?:ed|s|ing)?|produc(?:e|ed|es|ing)|stor(?:e|ed|es|ing))\b",
    re.IGNORECASE,
)
_NEGATION = re.compile(
    r"\b(?:not|never|no|cannot|unable\s+to|fail(?:ed|s)?\s+to|\w+n['\u2019]t)(?:\b|(?=\s))", re.IGNORECASE
)
# A creation word right after a filename, as a passive claim ("x.csv was saved") or a
# negated/failed one ("x.csv could not be saved", "Saving x.csv failed").
_PASSIVE = re.compile(
    r"\s+(?:was|were|has\s+been|have\s+been|is\s+now)\s+(saved|created|generated|written|exported|produced|stored)\b",
    re.IGNORECASE,
)
_FAILED_AFTER = re.compile(
    r"\s+(?:failed\b|did\s+not\s+work|didn['\u2019]t\s+work|"
    r"(?:was|were|could|can|has|have)\s*(?:not|n['\u2019]t)\s+(?:be\s+|been\s+)?"
    r"(?:saved|created|generated|written|exported|produced|stored)\b)",
    re.IGNORECASE,
)
# Hypothetical or past-session wording: not a claim that the file was saved this turn.
_NON_CLAIM = re.compile(
    r"\b(?:would|could|should|can|will|want|like|please|if|earlier|previously)\b", re.IGNORECASE
)
_SENTENCE_END = re.compile(r"[.!?](?:\s|$)|;|\n\s*\n")


@dataclass
class KnownFiles:
    """Trusted context from the app (never from the model's text).

    work_dir: the sandbox folder the tool calls ran in (written paths are relative to it).
    analysis_file: the file the user selected, as an absolute path (or None).
    source_paths: the folder or file a work_dir mirror links to (ToolChatWorker.read_paths).
    """

    work_dir: str | None = None
    analysis_file: str | None = None
    source_paths: Iterable[str] = field(default_factory=tuple)


def _strip_dot(name: str) -> str:
    while name.startswith("./"):
        name = name[2:]
    return name


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _exact_case_exists(root: str, relative: str) -> bool:
    """True if root/relative is an existing file whose every path component matches the
    directory listing exactly: macOS volumes are usually case-insensitive, this check is not."""
    current = root
    parts = relative.split("/")
    for i, part in enumerate(parts):
        try:
            if part not in os.listdir(current):
                return False
        except OSError:
            return False
        current = os.path.join(current, part)
        if i < len(parts) - 1 and not os.path.isdir(current):
            return False
    return os.path.isfile(current)


class _Resolver:
    def __init__(self, written: set[str], known: KnownFiles | None) -> None:
        known = known or KnownFiles()
        self.written = {posixpath.normpath(_strip_dot(w)) for w in written}
        self.work_roots = abs_and_real_paths([known.work_dir])
        self.source_dirs: list[str] = []
        self.source_files: list[str] = []
        for path in known.source_paths or ():
            target = self.source_dirs if os.path.isdir(path) else self.source_files
            abs_and_real_paths([path], into=target)
        self.analysis_names: set[str] = set()
        if known.analysis_file:
            absolute = os.path.abspath(known.analysis_file)
            self.analysis_names = {absolute, os.path.realpath(absolute), os.path.basename(absolute)}
        # Real locations a work_dir symlink may point to: the work folder itself, plus the
        # source folder/file it mirrors (that link is the user's real file, which is known).
        self.allowed_real = [os.path.realpath(p) for p in (*self.work_roots, *self.source_dirs, *self.source_files)]

    def _relative_to_work(self, name: str) -> str | None:
        if not name.startswith("/"):
            return name
        for root in self.work_roots:
            if _inside(name, root) and name != root:
                return name[len(root.rstrip("/")) + 1:]
        return None

    def written_match(self, mentioned: str) -> bool:
        """Qualified paths must match exactly after normalization (case-sensitive). A bare name
        is accepted only for one unambiguous written path."""
        name = posixpath.normpath(_strip_dot(mentioned))
        relative = self._relative_to_work(name)
        if relative is None:
            return False
        if "/" in relative:
            return relative in self.written
        return sum(posixpath.basename(path) == relative for path in self.written) == 1

    def _real_ok(self, path: str) -> bool:
        real = os.path.realpath(path)
        return any(_inside(real, root) for root in self.allowed_real)

    def exists(self, mentioned: str) -> bool:
        name = _strip_dot(mentioned)
        if ".." in name.split("/"):
            return False  # never resolve traversal, even if it would land inside a root
        name = posixpath.normpath(name)
        if name in self.analysis_names:
            return True
        if name.startswith("/"):
            if name in self.source_files:
                return True
            for root in (*self.work_roots, *self.source_dirs):
                if _inside(name, root) and name != root:
                    rel = name[len(root.rstrip("/")) + 1:]
                    if _exact_case_exists(root, rel) and self._real_ok(name):
                        return True
            return False
        if any(os.path.basename(f) == name for f in self.source_files):
            return True
        for root in (*self.work_roots[:1], *self.source_dirs):
            if _exact_case_exists(root, name) and self._real_ok(os.path.join(root, name)):
                return True
        return False


def _context(text: str, start: int, end: int) -> tuple[str, str]:
    """(sentence text before the mention, sentence text after it)."""
    before = _SENTENCE_END.split(text[:start])[-1]
    after = _SENTENCE_END.split(text[end:])[0]
    return before, after


def _negated_creation(before: str, after: str) -> bool:
    """The mention is the object of a clearly negated or failed save/creation."""
    if _FAILED_AFTER.match(after) and _CREATION.search(before + after):
        return True
    claims = list(_CREATION.finditer(before))
    if not claims:
        return False
    clause = re.split(r"\b(?:and|but)\b|,", before[:claims[-1].start()], flags=re.IGNORECASE)[-1]
    return bool(_NEGATION.search(clause))


def _creation_claim(before: str, after: str) -> bool:
    """The mention is described as saved/created/... this turn (existing heuristic, kept)."""
    # A new reference clause does not inherit a preceding save claim. Lists of saved
    # filenames still inherit it, including a single-newline bullet list.
    before = re.split(r"\b(?:and|but)\s+(?:(?:I|we)\s+)?(?:read|used|analyzed|inspected)\b",
                      before, flags=re.IGNORECASE)[-1]
    passive = _PASSIVE.match(after)
    if passive:
        before += " " + passive.group(0)
    claims = list(_CREATION.finditer(before))
    if not claims:
        return False
    clause = re.split(r"\b(?:and|but)\b|,", before[:claims[-1].start()], flags=re.IGNORECASE)[-1]
    return not (_NON_CLAIM.search(clause) or _NEGATION.search(clause) or _FAILED_AFTER.match(after))


def find_violations(text: str, written_this_turn: set[str], known: KnownFiles | None = None) -> list[str]:
    """Human-readable problems with `text`. `written_this_turn` holds the real relative paths
    written this turn (every run_pandas_code call's files_written, across all rounds); `known`
    is the trusted context for the allowlist. Empty list means the text is clean."""
    violations: list[str] = []

    pipe_rows = _PIPE_ROW.findall(text)
    if len(pipe_rows) >= _MIN_TABLE_ROWS:
        violations.append(
            f"the answer contains what looks like a markdown table ({len(pipe_rows)} lines "
            "with '|') typed directly in the text, instead of only the real saved table widget"
        )

    for match in _MD_IMAGE.finditer(text):
        target = match.group(1)
        violations.append(
            f"the answer uses markdown image syntax for '{target}' - this chat does not render "
            "markdown, so that shows as broken literal text; the real image (if one was saved "
            "this turn) is already shown as its own widget below the message"
        )

    resolver = _Resolver(written_this_turn, known)
    unknown_mentions: dict[str, bool] = {}  # name -> True while every mention is negated
    claimed: set[str] = set()
    for match in _FILENAME_MENTION.finditer(text):
        mentioned = match.group("quoted") or match.group("bare")
        before, after = _context(text, match.start(), match.end())
        if resolver.written_match(mentioned):
            continue
        if resolver.exists(mentioned):
            if mentioned not in claimed and _creation_claim(before, after):
                claimed.add(mentioned)
                violations.append(
                    f"the answer names '{mentioned}' as if it were saved this turn, but no "
                    "run_pandas_code call this turn actually wrote a file with that name"
                )
            continue
        negated = _negated_creation(before, after)
        unknown_mentions[mentioned] = unknown_mentions.get(mentioned, True) and negated

    for mentioned, only_negated in unknown_mentions.items():
        if not only_negated:
            violations.append(
                f"the answer names '{mentioned}', but no such file was saved this turn, it is "
                "not the user's selected file, and it does not exist in the analysis folder"
            )

    return violations

