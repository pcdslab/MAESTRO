"""Runs LLM-written pandas/numpy code against one run's result files, in a subprocess.

Two layers of protection:

1. A static check before anything runs (guard rail against a fallible model): an import
   allowlist checked by parsing the code, and a block on __import__/eval/exec/compile.
2. OS-level isolation for the process itself (macOS sandbox-exec), so even code that gets
   around the static check cannot reach the rest of the computer:
   - no network, no starting other programs, no fork;
   - reading is allowed only for the Python runtime, the run's working folder, and the
     exact file/folder the user pointed the chat at; the rest of the home folder,
     /Volumes and the temp folders are unreadable;
   - writing is allowed only into the working folder (inside the app's workspace) and a
     private scratch folder - never into the user's own folders;
   - a stripped environment (no inherited variables), and limits on open files, file size
     and CPU time.

The working folder is always inside the app's workspace. When the user picks a folder
outside it, a mirror folder with read-only links to its files is created in the workspace
(working_dir_for), so the code can read the user's files by relative path while anything it
writes stays in the workspace. Users copy results out with "Save to project folder".

Usage: the LLM is given a `run_pandas_code` tool (see main.py's tool-calling loop). The
code it writes should read files by relative path (e.g. "percolator/percolator.target.
peptides.txt"), and write any output (a CSV, a saved figure) by relative path too, so it
lands in that run's own folder.
"""

import ast
import hashlib
import json
import os
import site
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from proteomics_assistant.core import paths
from proteomics_assistant.core.engines import ENGINE_KEYS
from proteomics_assistant.core.real_paths import abs_and_real_paths

ALLOWED_IMPORTS = {
    "pandas", "numpy", "json", "math", "statistics", "re", "collections", "itertools",
    # Added after a real request for 'ast' (ast.literal_eval): none of these can touch the
    # filesystem, network, or another process - they are pure data/text/parsing helpers, so
    # letting the model use them does not widen the sandbox's actual protection boundary.
    "ast", "datetime", "functools", "heapq", "bisect", "decimal", "fractions", "textwrap", "string",
    "random",  # pure computation (sampling/shuffling), same as the others above - no file/network/process access
    "matplotlib",  # chart generation; backend is forced to Agg below so it only ever writes a file
}

# Builtins that would let code reach an otherwise-disallowed module (or arbitrary code) without
# ever writing an `import` statement - ast.walk() only sees Import/ImportFrom nodes, so a call to
# one of these is invisible to the check above unless rejected separately. Confirmed exploitable:
# `__import__("os")` ran "os" successfully before this check existed.
_DANGEROUS_CALLS = {"__import__", "eval", "exec", "compile"}
# 20s was fine for pandas-only calls; matplotlib's first import in a fresh process can spend a
# few extra seconds building its font cache, on top of actually rendering - 30s gives that room
# without meaningfully changing how long a genuine infinite loop is allowed to run.
DEFAULT_TIMEOUT_SECONDS = 30
_STDOUT_LIMIT = 8000  # characters; a runaway print loop must not flood the chat
MAX_IMAGES_PER_CALL = 20  # hard cap - see the check in run_code() for why


class RejectedCode(Exception):
    """Raised when the code fails the static check, before anything runs."""


def _fail(error: str, stdout: str = "", stderr: str = "", files_written: list[str] | None = None) -> dict:
    """The failure result dict run_code returns (same keys, same order as the success dict)."""
    return {"ok": False, "stdout": stdout, "stderr": stderr, "error": error, "files_written": files_written or []}


def _strip_markdown_fence(code: str) -> str:
    """Models often wrap tool-call code in a ```python ... ``` fence out of habit. Strip it if present."""
    stripped = code.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        lines = lines[1:]  # drop the opening ``` or ```python line
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines)
    return stripped


def _autofix_bare_escapes(code: str) -> str:
    """Qwen2.5 reproducibly emits a literal backslash+letter (\\t, \\n, \\r) OUTSIDE any string
    literal, in two different roles, both confirmed in real tool calls (not sampling noise - the
    \\t case reproduces even at temperature=0):

    1. As a value, e.g. sep=\\t) - it meant the tab character, just forgot the quotes.
    2. As a statement separator, e.g. "import pandas as pd\\n\\ndf = ..." all on one line - it
       meant "new line" but emitted the two-character escape instead of a real newline.

    Outside a string, \\t/\\n/\\r is always a Python SyntaxError, so there is nothing valid this
    could otherwise mean - turning it into what was clearly intended cannot break correct code.
    \\t becomes a quoted "\\t" (case 1); \\n and \\r become a real newline (case 2 - overwhelmingly
    the common one when it's \\n specifically).

    A small character-by-character scan is used, not a regex: regex cannot reliably tell whether
    a given position is inside a string literal (consider "it's \\t a trap" - the backslash there
    is INSIDE a string and must be left alone). Tracking quote state as we go gets this right.
    Limitation: does not special-case triple-quoted strings; not needed for the short pandas
    snippets this sandbox runs.
    """
    out: list[str] = []
    i, n = 0, len(code)
    quote: str | None = None
    while i < n:
        ch = code[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(code[i + 1])  # copy an escaped char inside a string verbatim
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n and code[i + 1] in "tnr":
            out.append('"\\t"' if code[i + 1] == "t" else "\n")
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _autofix_fstring_backslash(code: str) -> str:
    """qwen3 almost always writes f"{spec[\\"title\\"]}" on its first attempt: a backslash inside an
    f-string's {...} field is a SyntaxError ("unexpected character after line continuation
    character"). It clearly meant a dict key, so inside {...} of a single-line f-string an escaped
    quote becomes the other quote kind: f"{spec['title']}" (valid on every Python version).
    Same quote-state scan as _autofix_bare_escapes; only f-string replacement fields are touched.
    """
    out: list[str] = []
    i, n = 0, len(code)
    while i < n:
        ch = code[i]
        if ch == "#":  # comment: copy to end of line
            end = code.find("\n", i)
            end = n if end == -1 else end
            out.append(code[i:end])
            i = end
            continue
        if ch not in "'\"":
            out.append(ch)
            i += 1
            continue
        # string prefix = identifier chars right before the quote (r, b, f, rb, fr, ...)
        j = i
        while j > 0 and code[j - 1].isalpha():
            j -= 1
        prefix = code[j:i].lower()
        quote = ch
        if code[i : i + 3] == quote * 3:  # triple-quoted: copy verbatim, not handled
            end = code.find(quote * 3, i + 3)
            end = n if end == -1 else end + 3
            out.append(code[i:end])
            i = end
            continue
        is_f = "f" in prefix and len(prefix) <= 2
        other = "'" if quote == '"' else '"'
        out.append(ch)
        i += 1
        depth = 0
        while i < n and code[i] != "\n":
            c = code[i]
            if c == "\\" and i + 1 < n:
                if is_f and depth > 0 and code[i + 1] in "'\"":
                    out.append(other)
                else:
                    out.append(code[i : i + 2])
                i += 2
                continue
            if is_f and c in "{}" and code[i : i + 2] in ("{{", "}}") and depth == 0:
                out.append(code[i : i + 2])
                i += 2
                continue
            if is_f and c == "{":
                depth += 1
            elif is_f and c == "}" and depth > 0:
                depth -= 1
            out.append(c)
            i += 1
            if c == quote and depth == 0:
                break
    return "".join(out)


def _parse_with_autofix(code: str) -> tuple[str, ast.AST]:
    try:
        return code, ast.parse(code)
    except SyntaxError:
        fixed = _autofix_fstring_backslash(_autofix_bare_escapes(code))
        if fixed == code:
            raise
        return fixed, ast.parse(fixed)  # let a second failure propagate as-is


# Charts are saved on a white background: white/near-white plot elements are invisible, and the
# user asked for black to be banned as well. Prompt rules alone are not reliable with this model,
# so any such color literal passed to a plot element is rewritten before the code runs.
_COLOR_KWARGS = {"color", "colors", "c", "facecolor", "facecolors", "fc", "edgecolor", "edgecolors", "ec"}
_TEXT_CALLS = {"text", "annotate", "title", "suptitle", "xlabel", "ylabel", "set_title", "set_xlabel", "set_ylabel", "legend"}
_LIGHT_REPLACEMENT = "tab:orange"
_DARK_REPLACEMENT = "tab:purple"


def _replacement_for(value: str) -> str | None:
    from matplotlib.colors import to_rgb

    try:
        r, g, b = to_rgb(value)
    except ValueError:
        return None  # not a color (e.g. "none"), leave as is
    luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if luminance > 0.8:
        return _LIGHT_REPLACEMENT
    if luminance < 0.15:
        return _DARK_REPLACEMENT
    return None


def _recolor_invisible(tree: ast.AST) -> bool:
    """Rewrite white/black-ish color string literals in plot calls. Returns True if anything changed."""
    # Expressions whose string literals are colors: the color kwarg values themselves, plus the
    # right-hand side of any assignment to a variable later passed as a color kwarg (e.g.
    # colors = ["red" if ... else "lightgray" ...]; plt.vlines(..., colors=colors)). Only these
    # are touched - a blanket rewrite would also hit unrelated strings like open(path, "w").
    color_exprs: list[ast.AST] = []
    color_names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        if func_name in _TEXT_CALLS:
            continue  # black text/labels are fine to read on white
        for kw in node.keywords:
            if kw.arg in _COLOR_KWARGS:
                color_exprs.append(kw.value)
                color_names.update(n.id for n in ast.walk(kw.value) if isinstance(n, ast.Name))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in color_names for t in node.targets
        ):
            color_exprs.append(node.value)

    changed = False
    for expr in color_exprs:
        for sub in _color_values(expr):
            new = _replacement_for(sub.value)
            if new:
                sub.value = new
                changed = True
    return changed


def _color_values(expr: ast.AST):
    """String literals that can end up as the color itself. Not every string in the expression:
    in `"tab:blue" if m["type"] == "b" else "tab:red"` the "b" (a valid matplotlib color, dark
    blue) is a comparison value, and rewriting it silently broke the condition."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        yield expr
    elif isinstance(expr, ast.IfExp):
        yield from _color_values(expr.body)
        yield from _color_values(expr.orelse)
    elif isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        for element in expr.elts:
            yield from _color_values(element)
    elif isinstance(expr, (ast.ListComp, ast.GeneratorExp, ast.SetComp)):
        yield from _color_values(expr.elt)
    elif isinstance(expr, ast.DictComp):
        yield from _color_values(expr.value)
    elif isinstance(expr, ast.Dict):
        for value in expr.values:
            yield from _color_values(value)


def _check_imports(code: str) -> str:
    """Returns the (possibly auto-fixed) code after a successful parse."""
    try:
        code, tree = _parse_with_autofix(code)
    except SyntaxError as exc:
        raise RejectedCode(f"syntax error: {exc}") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [(node.module or "").split(".")[0]]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _DANGEROUS_CALLS:
            raise RejectedCode(
                f"calling {node.func.id}() is not allowed here - it can reach modules outside the "
                "allowed list without an import statement. Use a normal import of an allowed module instead."
            )
        else:
            continue
        for module in modules:
            if module and module not in ALLOWED_IMPORTS:
                hint = (
                    " This runs as a plain script, not a Jupyter notebook - there is no display(), "
                    "use print(df.to_string()) or print(df.head(10)) instead."
                    if module in ("IPython", "ipywidgets")
                    else ""
                )
                raise RejectedCode(
                    f"import of '{module}' is not allowed here. Allowed: {sorted(ALLOWED_IMPORTS)}.{hint}"
                )
    if _recolor_invisible(tree):
        code = ast.unparse(tree)
    return code


# Wraps the model's code so a bare "print(df.head())" and any uncaught exception both
# come back as plain text, instead of a raw traceback the user cannot act on.
_RUNNER_TEMPLATE = """
import resource as _resource
for _limit, _value in ((_resource.RLIMIT_NOFILE, 256), (_resource.RLIMIT_FSIZE, 2 << 30), (_resource.RLIMIT_CPU, {cpu_seconds})):
    try:
        _resource.setrlimit(_limit, (_value, _value))
    except (ValueError, OSError):
        pass
del _resource, _limit, _value
import sys, traceback
{prelude}
try:
{indented_code}
except Exception:
    print("SANDBOX_ERROR", file=sys.stderr)
    traceback.print_exc()
    sys.exit(1)
"""


SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def _sb_quote(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _with_real(path_list) -> list[str]:
    """Each path plus its fully resolved form: the sandbox matches the real path
    (e.g. /private/var/... rather than /var/...)."""
    return abs_and_real_paths(path_list)


def _file_mtimes(folder: Path) -> dict[Path, int]:
    """Every file under `folder` (relative path) -> its mtime_ns, to see what a run wrote."""
    return {p.relative_to(folder): p.stat().st_mtime_ns for p in folder.rglob("*") if p.is_file()}


def _runtime_read_paths() -> list[str]:
    """Where the Python runtime that runs the script lives (stdlib, site-packages, the .app)."""
    found = [sys.prefix, sys.base_prefix, sys.exec_prefix, os.path.dirname(sys.executable)]
    try:
        found += site.getsitepackages()
    except AttributeError:
        pass
    if getattr(sys, "frozen", False):
        found.append(getattr(sys, "_MEIPASS", ""))
        bundle = paths.app_bundle_path()
        if bundle:
            found.append(str(bundle))
    return found


def _workspace_parts(path: Path) -> tuple[str, ...]:
    """Components of `path` (symlinks resolved) below the workspace root; () for the root itself."""
    return path.resolve().relative_to(paths.workspace_dir().resolve()).parts


def _is_run_dir(path: Path) -> bool:
    """workspace/<engine>/runs/<timestamp>, where a search wrote its results."""
    parts = _workspace_parts(path)
    return len(parts) == 3 and parts[0] in ENGINE_KEYS and parts[1] == "runs"


def _needs_mirror(source: Path) -> bool:
    """Workspace folders the code must not write in directly: the root and the folders above the
    runs (the code could rename or delete every run under them), and a run's percolator/ (the
    search results themselves, write-protected by _sandbox_profile)."""
    parts = _workspace_parts(source)
    if parts and parts[0] in ENGINE_KEYS:
        return len(parts) < 3 or (len(parts) > 3 and parts[3] == "percolator")
    return len(parts) < 2


# Written by the search and Percolator, never by generated code: protected from being
# overwritten, renamed or deleted when the code runs in a run folder.
_PROTECTED_RUN_FILES = ("fdr_summary.json", "target.pin", "decoy.pin")
_PROTECTED_RUN_FOLDERS = ("percolator",)


def _protected_write_rules(work_dir: Path) -> list[str]:
    if not _is_run_dir(work_dir):
        return []
    literals = _with_real([str(work_dir), *(str(work_dir / name) for name in _PROTECTED_RUN_FILES)])
    subpaths = _with_real([str(work_dir / name) for name in _PROTECTED_RUN_FOLDERS])
    return [
        "(deny file-write* "
        + " ".join([*(f"(literal {_sb_quote(p)})" for p in literals), *(f"(subpath {_sb_quote(p)})" for p in subpaths)])
        + ")"
    ]


def _sandbox_profile(work_dir: Path, scratch: Path, read_paths: list[str]) -> str:
    readable = _with_real([*_runtime_read_paths(), str(work_dir), str(scratch), *read_paths])
    writable = _with_real([str(work_dir), str(scratch)])
    executables = [sys.executable]
    # python.org's bin/python3.x is a stub that re-execs the real interpreter inside Python.app.
    framework_python = Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
    if not getattr(sys, "frozen", False) and framework_python.is_file():
        executables.append(str(framework_python))
    executables = _with_real(executables)
    # The protected-results deny comes last: in a sandbox profile the last matching rule wins.
    return "\n".join(
        [
            "(version 1)",
            "(allow default)",
            "(deny network*)",
            "(deny process-fork)",
            "(deny process-exec*)",
            "(allow process-exec " + " ".join(f"(literal {_sb_quote(e)})" for e in executables) + ")",
            "(deny mach-lookup)",
            "(deny appleevent-send)",
            '(deny file-read* (subpath "/Users") (subpath "/Volumes") (subpath "/private/var/folders") (subpath "/private/tmp"))',
            "(allow file-read-metadata)",
            "(allow file-read* " + " ".join(f"(subpath {_sb_quote(r)})" for r in readable) + ")",
            "(deny file-write*)",
            "(allow file-write* "
            + " ".join(f"(subpath {_sb_quote(w)})" for w in writable)
            + ' (literal "/dev/null"))',
            *_protected_write_rules(work_dir),
        ]
    )


def _sandbox_env(scratch: Path) -> dict:
    """A minimal environment: nothing from the app's own environment is passed through."""
    home = scratch / "home"
    tmp = scratch / "tmp"
    mpl = scratch / "matplotlib"  # kept between runs, so matplotlib builds its font cache once
    for d in (home, tmp, mpl):
        d.mkdir(parents=True, exist_ok=True)
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
        # Non-interactive, file-only backend: without it plt.show() hangs forever.
        "MPLBACKEND": "Agg",
        "MPLCONFIGDIR": str(mpl),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def is_inside_workspace(path: str | Path) -> bool:
    return paths.is_inside_workspace(path)


def working_dir_for(source_dir: str, source_file: str | None = None) -> tuple[str, list[str]]:
    """(working folder, extra read-only paths) for analyzing `source_dir` (or one file in it).

    A folder inside the workspace is used as it is, except the ones _needs_mirror lists. For
    those and for a folder outside the workspace, the working folder is a mirror in
    workspace/analyses/ holding links to the source's top-level entries (or to the one picked
    file): relative paths work as before, the sandbox may read the source but not write
    through the links, and everything the code writes stays in the mirror. The same source
    always gets the same mirror, so files written in earlier sessions are still there.
    """
    source = Path(source_dir).resolve()
    if is_inside_workspace(source) and not _needs_mirror(source):
        return str(source), []
    key = str(source / source_file) if source_file else str(source)
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    mirrors = paths.analysis_mirrors_dir()
    mirror = mirrors / f"{(source_file or source.name)[:60]}-{digest}"
    # Listed before the mirror is created: a missing source folder raises here and leaves no
    # empty mirror folder behind in the workspace. A mirror never links to itself or to the
    # analyses/ folder that contains it (picking the workspace root or analyses/).
    own = {mirrors.resolve(), mirrors.resolve() / mirror.name}
    entries = [source / source_file] if source_file else [e for e in sorted(source.iterdir()) if e not in own]
    mirror.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        link = mirror / entry.name
        if link.is_symlink() or not link.exists():
            if link.is_symlink():
                link.unlink()
            link.symlink_to(entry)
    return str(mirror), [key]


def _run_subprocess(command, cwd: str, env: dict, timeout: float, should_stop) -> tuple:
    """subprocess.run(capture_output=True, text=True, timeout=timeout), plus: the process is
    killed as soon as should_stop() turns True (checked every 0.1 s).
    Returns (completed or None, timed_out, cancelled)."""
    process = subprocess.Popen(  # noqa: S603
        command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env
    )
    deadline = time.monotonic() + timeout
    with process:
        while True:
            try:
                stdout, stderr = process.communicate(timeout=min(0.1, max(0.0, deadline - time.monotonic())))
                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr), False, False
            except subprocess.TimeoutExpired:
                stopped = should_stop is not None and should_stop()
                if stopped or time.monotonic() >= deadline:
                    process.kill()
                    process.communicate()
                    return None, not stopped, bool(stopped)


def run_code(
    code,
    run_dir: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    read_paths: list[str] | None = None,
    should_stop=None,
    prelude: str = "",
) -> dict:
    """Run `code` with cwd=run_dir in an OS-sandboxed subprocess. Returns a JSON-serializable dict.

    `run_dir` must be inside the app's workspace (see working_dir_for); it is the only place
    the code can write. `read_paths` are extra files/folders it may read (never write).
    `prelude`: app-written source run before `code`, outside the import check (e.g. the
    read_spectra() definition from mgf_spectra.sandbox_prelude).
    `should_stop`: when it returns True (Stop), the subprocess is killed and the call returns
    a cancelled failure without any of its output.

    `code` is whatever the tool call's "code" argument deserialized to - normally a str, but
    tool-calling models occasionally emit something else (e.g. a nested object). That must come
    back as an ordinary error the model can see and correct, not a Python exception.
    """
    if not isinstance(code, str):
        return _fail(f"the 'code' argument must be a plain string of Python source, got {type(code).__name__}")

    run_path = Path(run_dir)
    if not run_path.is_dir():
        return _fail(f"run_dir does not exist: {run_dir}")
    if not is_inside_workspace(run_path):
        return _fail(f"run_dir is outside the app's workspace and cannot be used for analysis: {run_dir}")
    if not os.path.exists(SANDBOX_EXEC):
        return _fail("the macOS sandbox (sandbox-exec) is not available, so generated code is not run")

    code = _strip_markdown_fence(code)
    try:
        code = _check_imports(code)
    except RejectedCode as exc:
        return _fail(str(exc))

    # Keyed by mtime, not just presence: a run_dir used across many calls (or many sessions)
    # commonly already has a file with the name the model picks again (e.g. "qvalue_hist.png")
    # - a plain before/after set difference misses that overwrite entirely, since the path was
    # already in "before". Confirmed real bug: a second call that genuinely rewrote an existing
    # file's content reported files_written=[], which then made claim_guard treat the model's
    # true "saved as X" statement as a fabrication. mtime_ns changes on every write, including a
    # same-size overwrite, so this catches a rewrite that a content-free identity check would not.
    before = _file_mtimes(run_path)

    indented = "\n".join(f"    {line}" for line in code.splitlines()) or "    pass"
    script = _RUNNER_TEMPLATE.format(indented_code=indented, cpu_seconds=timeout + 5, prelude=prelude)

    scratch = paths.sandbox_scratch_dir()
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, dir=scratch) as f:
        f.write(script)
        script_path = f.name

    # In a packaged .app, sys.executable is the app's own bundled binary, which has no generic
    # "run this .py file" mode - it only knows how to start the GUI, unless given this flag
    # (intercepted at the very top of app_launcher.py, before Qt/Ollama load). In dev,
    # sys.executable is a real python3 interpreter, so a plain script path works as-is.
    interpreter = (
        [sys.executable, "--run-sandbox-script", script_path]
        if getattr(sys, "frozen", False)
        else [sys.executable, "-I", script_path]
    )
    profile = _sandbox_profile(run_path, scratch, list(read_paths or []))
    command = [SANDBOX_EXEC, "-p", profile, *interpreter]
    # MPLBACKEND=Agg (in _sandbox_env) forces matplotlib's non-interactive, file-only backend
    # before Python even starts - this subprocess has no display, so the default (macosx)
    # backend would either error out or try to open a real window.
    env = _sandbox_env(scratch)
    cancelled = False
    try:
        completed, timed_out, cancelled = _run_subprocess(command, str(run_path), env, timeout, should_stop)
    finally:
        Path(script_path).unlink(missing_ok=True)

    if cancelled:
        # Stopped by the user: whatever the code printed or wrote so far is not a result.
        return _fail("the run was cancelled by the user before it finished")

    after = _file_mtimes(run_path)
    files_written = sorted(
        str(rel) for rel, mtime in after.items() if rel not in before or before[rel] != mtime
    )

    if timed_out:
        return _fail(f"code did not finish within {timeout} seconds and was stopped", files_written=files_written)

    stdout = completed.stdout[-_STDOUT_LIMIT:]
    if completed.returncode != 0:
        return _fail(
            f"code exited with status {completed.returncode}",
            stdout=stdout,
            stderr=completed.stderr[-_STDOUT_LIMIT:],
            files_written=files_written,
        )

    image_files = [p for p in files_written if p.lower().endswith((".png", ".jpg", ".jpeg"))]
    if len(image_files) > MAX_IMAGES_PER_CALL:
        # Generic hard cap, not specific to any one file type - the real, named risk is a
        # request like "draw all the spectra in this file" against a many-thousand-spectrum
        # MGF, which would otherwise happily try to render thousands of PNGs in one call. The
        # files already written are left on disk (deleting on a guess is its own risk), but the
        # call itself is reported as failed so the model (and claim_guard) both treat it as one -
        # it must not claim success or describe these images as the real result.
        return _fail(
            f"this call produced {len(image_files)} images, over the limit of "
            f"{MAX_IMAGES_PER_CALL} per call. Ask the user to narrow the request down to at "
            f"most {MAX_IMAGES_PER_CALL} specific items instead of generating this many at once.",
            stdout=stdout,
            files_written=files_written,
        )

    result = {"ok": True, "stdout": stdout, "stderr": "", "error": None, "files_written": files_written}
    if not stdout.strip():
        # Reproduced, real failure mode: code that "succeeds" (e.g. a bare `len(df)` with no
        # print()) returns empty stdout, and the model then invented a plausible-looking number
        # instead of noticing there was nothing to report. This is attached directly to the tool
        # result - the one message the model sees right when it matters - not just the system
        # prompt, since that alone did not stop the fabrication in testing.
        result["note"] = (
            "This ran without error but printed nothing - stdout is empty. There is no real data "
            "here to report. Add print(...) around what you want to see and run again, or tell the "
            "user plainly that nothing was printed. Do not state any number or row you did not "
            "actually see printed."
        )
    return result


if __name__ == "__main__":
    import sys as _sys

    print(json.dumps(run_code(_sys.argv[1], _sys.argv[2]), indent=2))
