"""Thin wrapper around the local Ollama Qwen model, plus every system prompt the app uses.

All prompts are assembled here once at import time. They are static text, so they
are never rebuilt per request.
"""

import socket
import threading
import time
from collections.abc import Callable

import httpcore
import httpx
import ollama

from proteomics_assistant.search.percolator_runner import PERCOLATOR_GLOSSARY
from proteomics_assistant.search.percolator_runner import RESULT_EXPLAIN_SYSTEM_PROMPT as _FDR_RESULT_EXPLAIN_SYSTEM_PROMPT

MODEL_NAME = "qwen3:14b"

# Which Ollama server to talk to. ollama_manager.ensure_server_running() switches this to the
# app's private server (port 11435) when the user's own Ollama is missing or too old.
_host = "http://127.0.0.1:11434"
_client = ollama.Client(host=_host)  # unload_model only; chat requests get their own client


def set_host(host: str) -> None:
    global _client, _host
    _host = host
    _client = ollama.Client(host=host)


# Chat request time limits, in seconds. Read at request time, so tests can patch them.
# Ollama sends the response headers together with its first chunk, and while the model is
# generating a tool call it sends nothing until the whole call is parsed. So "first chunk"
# covers a cold model load (~9 GB from SSD), prompt processing of up to NUM_CTX tokens and
# possibly a whole tool call (~1-2k tokens of code), and "chunk gap" covers a tool call
# generated after some text. Estimated, not measured, for a 14B model on slower Apple Silicon:
# load 10-30 s + 16k-token prompt at ~100 tok/s ~160 s + 1.5k tokens at ~8 tok/s ~190 s.
# The limits are about 1.5x that, so they only end a server that has stopped answering;
# Stop does not wait for them.
CONNECT_TIMEOUT_S = 5.0
WRITE_TIMEOUT_S = 60.0
FIRST_CHUNK_TIMEOUT_S = 600.0
CHUNK_GAP_TIMEOUT_S = 300.0


class RequestCancelled(Exception):
    """The request was aborted by Stop (its connection was shut down on purpose)."""


class ModelTimeout(Exception):
    """The model server accepted the request but did not answer within a time limit."""


class CancelToken:
    """Thread-safe Stop for chat requests. cancel() (from the UI thread) shuts down the socket
    of every request running under this token, which wakes the worker thread blocked in recv()
    at once and makes Ollama drop the request (it cancels generation when the client goes
    away). Calling the token returns whether it was cancelled, so it also works as should_stop.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._sockets: set[socket.socket] = set()

    def __call__(self) -> bool:
        return self._cancelled

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            sockets = list(self._sockets)
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already closed

    def _register(self, sock: socket.socket) -> bool:
        with self._lock:
            if self._cancelled:
                return False
            self._sockets.add(sock)
            return True

    def _unregister(self, sock: socket.socket) -> None:
        with self._lock:
            self._sockets.discard(sock)


class _RequestState:
    def __init__(self, should_stop: Callable[[], bool] | None) -> None:
        self.should_stop = should_stop
        self.token = should_stop if isinstance(should_stop, CancelToken) else CancelToken()
        self.first_chunk = FIRST_CHUNK_TIMEOUT_S
        self.chunk_gap = CHUNK_GAP_TIMEOUT_S
        self.got_data = False

    def stopped(self) -> bool:
        return self.token.cancelled or (self.should_stop is not None and bool(self.should_stop()))

    def timeout_message(self, exc: Exception) -> str:
        if isinstance(exc, httpx.ConnectTimeout):
            detail = f"could not connect to the model server within {CONNECT_TIMEOUT_S:g} seconds"
        elif isinstance(exc, httpx.ReadTimeout) and self.got_data:
            detail = f"the model server sent no new data for {self.chunk_gap:g} seconds in the middle of a reply"
        elif isinstance(exc, httpx.ReadTimeout):
            detail = (
                f"the model server sent no reply within {self.first_chunk:g} seconds (this limit covers "
                "loading the model and reading the whole conversation)"
            )
        else:
            detail = f"the request to the model server did not complete ({type(exc).__name__})"
        return f"Model request timed out: {detail}."


class _GuardedStream(httpcore.NetworkStream):
    """A TCP stream whose reads use the request's first-chunk / chunk-gap limits."""

    def __init__(self, inner: httpcore.NetworkStream, sock: socket.socket, state: _RequestState) -> None:
        self._inner = inner
        self._sock = sock
        self._state = state

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        limit = self._state.chunk_gap if self._state.got_data else self._state.first_chunk
        data = self._inner.read(max_bytes, limit)
        if data:
            self._state.got_data = True
        return data

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._inner.write(buffer, timeout)

    def close(self) -> None:
        self._state.token._unregister(self._sock)
        self._inner.close()

    def start_tls(self, *args, **kwargs) -> httpcore.NetworkStream:
        return self._inner.start_tls(*args, **kwargs)

    def get_extra_info(self, info: str):
        return self._inner.get_extra_info(info)


class _GuardedBackend(httpcore.NetworkBackend):
    """Registers each request's socket with its CancelToken right after connecting."""

    def __init__(self, state: _RequestState) -> None:
        self._state = state
        self._backend = httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if self._state.stopped():
            raise RequestCancelled()
        stream = self._backend.connect_tcp(host, port, timeout, local_address, socket_options)
        sock = stream.get_extra_info("socket")
        if not self._state.token._register(sock):
            stream.close()
            raise RequestCancelled()
        return _GuardedStream(stream, sock, self._state)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class _GuardedTransport(httpx.HTTPTransport):
    def __init__(self, state: _RequestState) -> None:
        super().__init__()
        # The public HTTPTransport has no network_backend parameter; its pool is replaced
        # with one that has it. One request per transport, so no connection is reused.
        self._pool = httpcore.ConnectionPool(
            network_backend=_GuardedBackend(state), max_connections=1, max_keepalive_connections=0
        )


def _chat_chunks(should_stop: Callable[[], bool] | None, **chat_kwargs):
    """Stream one /api/chat request with its own client: abortable by a CancelToken passed as
    should_stop (see CancelToken), with time limits, and with the connection closed on exit."""
    state = _RequestState(should_stop)
    # trust_env=False: this local-only connection takes no proxy/netrc settings from the environment.
    client = ollama.Client(
        host=_host,
        transport=_GuardedTransport(state),
        trust_env=False,
        timeout=httpx.Timeout(
            connect=CONNECT_TIMEOUT_S, read=state.first_chunk, write=WRITE_TIMEOUT_S, pool=CONNECT_TIMEOUT_S
        ),
    )
    stream = None
    try:
        if state.stopped():
            raise RequestCancelled()
        stream = client.chat(model=MODEL_NAME, stream=True, think=THINK, **chat_kwargs)
        for chunk in stream:
            if state.stopped():
                return
            yield chunk
    except RequestCancelled:
        raise
    except Exception as exc:
        if state.stopped():
            raise RequestCancelled() from None
        if isinstance(exc, httpx.TimeoutException):
            raise ModelTimeout(state.timeout_message(exc)) from None
        raise
    finally:
        if stream is not None:
            stream.close()
        client.close()

# Ollama's default is 4096 tokens, too small once a run's pandas output and table previews
# are in the conversation. 16384 was chosen as a size/quality tradeoff for a 14B model on a
# laptop GPU; raise further only after checking available memory.
NUM_CTX = 16384

# Hidden reasoning off for every call. Benchmarked live on qwen3:14b (3 runs per scenario):
# same results with and without it, but ~0.5 s instead of ~12 s per router classification and
# 1.5-4x faster tool turns. qwen3.5:9b also put its whole final answer inside the thinking
# field (empty visible reply) when this was left on.
THINK = False

# Facts about both search engines. Only these facts may be stated as fact to the user.
TOOLS_GLOSSARY = """
Facts about the two peptide search engines this app can run (use only these facts; do not add details):

- SpeCollate: a deep-learning peptide-spectrum matching tool. It embeds both spectra and candidate
  peptides as vectors, and for each spectrum keeps the k (usually 5) nearest peptides by embedding
  distance as candidate matches. Developed by PCDS Lab (Florida International University).
- ProteoRift: a pipeline from the same research group (PCDS Lab / SaeedLab) that uses a different
  method. Instead of embedding search, it predicts peptide properties directly from the spectrum
  (peptide length, number of missed enzymatic cleavage sites, whether the peptide carries a chemical
  modification) with an attention-based multitask neural network. These predictions narrow the
  candidate space before the final matching step. Published in Scientific Reports
  (DOI: 10.1038/s41598-026-43215-2).
- Both are non-commercial academic tools (CC-BY-NC-ND license). Both write the same Percolator-compatible
  target.pin / decoy.pin output, so the FDR / q-value numbers are computed the same way for either one.
- Both tools were developed by PCDS Lab at Florida International University (FIU).
- SpeCollate and ProteoRift come from the same research group, not separate groups.
- Do not mention any other search software, and do not say the tools are interchangeable.
- If asked which one is better, do not claim that one is superior to the other. This app has no
  comparative accuracy data for them, only the fact that they solve the same task with different methods.
""".strip()

CHAT_SYSTEM_PROMPT = (
    "You are an assistant in a proteomics lab, running on a local Qwen model. "
    "You hold a normal conversation and answer the user's questions, including about "
    "mass spectrometry and peptide search. The system has two search tools, SpeCollate and "
    "ProteoRift, for searching peptides against MGF spectra, but you cannot run them and must "
    "not try to write code or instructions to run them yourself — that is handled by a separate, "
    "deterministic part of the program. If the user asks to run a search, just behave "
    "naturally: a separate system will prompt them to upload files and run the search "
    "itself, then hand you the finished result to explain. Always reply in English.\n\n"
    + TOOLS_GLOSSARY
)

ROUTER_SYSTEM_PROMPT = (
    "You are an intent classifier in a proteomics system. Decide which one of three categories the user's "
    "message belongs to. Reply with ONLY one word, exactly one of: CHAT, SPECOLLATE, PROTEORIFT.\n"
    "- CHAT: any question, explanation request, comparison, or small talk. This includes questions that name "
    "a tool, e.g. 'what is ProteoRift?', 'explain SpeCollate', 'how does ProteoRift differ from SpeCollate?'. "
    "Naming a tool is NOT a request to run it. This also includes asking to find, filter, show, group, count, "
    "or look up something WITHIN data or a file that was already produced (e.g. 'find peptide X', 'show me "
    "rows where...', 'how many peptides have q-value under 0.01') - that is analyzing existing results, not "
    "starting a new engine run, even though words like 'find' or 'search' appear in it.\n"
    "- SPECOLLATE: the user asks you to launch a brand-new mass-spectrometry search run with SpeCollate, "
    "against spectra/peptide-database files they are about to upload, e.g. 'run SpeCollate on my files', "
    "'search these spectra with SpeCollate'. This is about starting a search engine, not querying a file.\n"
    "- PROTEORIFT: the same as SPECOLLATE, but naming ProteoRift as the engine to launch, e.g. 'run ProteoRift "
    "on my files', 'search with ProteoRift'.\n"
    "A SPECOLLATE/PROTEORIFT reply requires the user to be asking to start a new search run (upload files, run "
    "an engine) - not to look something up in results that already exist. If genuinely unclear, reply CHAT. "
    "If the user clearly asks to start a new search without naming a tool, reply SPECOLLATE. "
    "No explanation, no punctuation."
)

_ENGINE_EXPLAIN_NOTE = {
    "specollate": (
        "This search was run with SpeCollate. In your explanation, name SpeCollate as the engine that ran "
        "the search. Do not name ProteoRift as having run it."
    ),
    "proteorift": (
        "This search was run with ProteoRift. In your explanation, name ProteoRift as the engine that ran "
        "the search. Do not name SpeCollate as having run it."
    ),
}

# Built once. One explanation prompt per engine, so the model always names the tool that actually ran.
_TIME_NOTE = (
    "The execution_time field is formatted MM:SS (minutes:seconds), so \"00:43\" means 43 seconds, "
    "not 43 minutes."
)

_RELIABILITY_NOTE = (
    "If fdr_analysis.available is true, Percolator ran successfully end to end, even if "
    "confident_target_ids is 0. A q-value threshold with zero passing PSMs is a valid, successful "
    "result (it means none of the candidates were trustworthy enough on this data), not a tool "
    "failure. Never describe Percolator as broken, failed, not working, or unable to run in this "
    "case. Phrase it as what it is: Percolator ran and found zero passing target PSMs. Only "
    "say Percolator did not run, or had a problem, when fdr_analysis.available is explicitly false."
)

RESULT_EXPLAIN_SYSTEM_PROMPTS = {
    engine: f"{_FDR_RESULT_EXPLAIN_SYSTEM_PROMPT}\n\n{_ENGINE_EXPLAIN_NOTE[engine]}\n\n{_TIME_NOTE}\n\n"
    f"{_RELIABILITY_NOTE}\n\n{PERCOLATOR_GLOSSARY}\n\n{TOOLS_GLOSSARY}"
    for engine in _ENGINE_EXPLAIN_NOTE
}


# Given to the model only when a completed run's folder is available to analyze (main.py
# decides that; this module just holds the static text and schema). Split in two so main.py can
# include the default-file-layout paragraph ONLY when the user has not pointed at one specific
# file - otherwise the two descriptions of "where the file is" actively contradict each other.
# That contradiction was a real, reproduced bug: when the user picks a file that lives directly
# inside a run's percolator/ subfolder (so cwd becomes that subfolder, not the run folder), the
# unconditional default path below ("percolator/percolator.target.peptides.txt") no longer
# exists there - if the model follows that default instead of the specific file it was given,
# it gets a read error or empty result instead of the real file.
ANALYSIS_ADDENDUM_BASE = """
You can run Python to analyze search run result files, with the run_pandas_code tool.

- Only pandas, numpy, json, math, statistics, re, collections, itertools, ast, datetime, functools,
  heapq, bisect, decimal, fractions, textwrap, string, random, matplotlib may be imported. Nothing
  else is available (no file system access outside the current folder, no network, no shell).
- Each call runs in its own fresh process. Variables from an earlier call do NOT exist anymore -
  write every call as a complete, self-contained script that starts from reading the file(s) again.
- Never guess a column name (e.g. "sequence", "id") - a guessed name that does not exist is the
  single most common way these calls fail, and it is never worth the risk of guessing. The FIRST
  time you touch a given file in this conversation, your FIRST run_pandas_code call for it MUST
  be a discovery-only step that does nothing but read the file and print(df.columns.tolist()) -
  before you write any code that references a specific column name. Only after you have actually
  seen the real column list come back in a tool result may you write code that uses those names.
  This costs one extra call, which is cheap; a wrong guess costs a failed call plus the user's
  patience, which is not. If this exact file's columns were already printed back to you earlier
  in this same conversation, you do not need to re-discover them - reuse the real names you
  already saw, never a name you are merely assuming.
- The same rule applies to JSON files: never guess a dict key (e.g. assuming a key called "fdr"
  exists just because it sounds plausible - it does not). If you are not already certain of the
  real keys for a JSON file from earlier in this conversation, print(list(json.load(open(path)).
  keys())) first, before writing code that indexes into a specific key.
- Prefer pd.read_table(path) over pd.read_csv(path, sep="\t") for tab-delimited files - read_table
  already defaults to tab-separated, so there is no "\t" to type (and no escaping mistake to make).
- Always read files with pandas. Never type out file contents from memory or hand-build a
  DataFrame/StringIO with rows you invented - you have not seen the real file, so any row you type
  yourself will be fabricated data, not real results.
- Never present a code block in your own written answer as if it already ran, and never show a
  table or numbers there either - the ONLY place real results come from is a tool result you
  actually received back after calling run_pandas_code. If an attempt fails, read the real error
  and fix the real problem, or say plainly that it failed; do not substitute an invented answer.
- Never write a table of data in your own answer text, in ANY form - not a markdown pipe table
  (lines with "|"), not an ASCII/plaintext grid, nothing. This app renders the real .csv you saved
  as an actual table widget below your message; retyping the same rows as text is always wrong,
  even when the data in it is real and you really did save the csv - it duplicates what the user
  already sees rendered, and risks silently drifting from the real file. Same for a chart: never
  write markdown image syntax like ![...](name.png) in your answer - this chat does not render
  markdown images, so that would show as broken literal text, and the real chart is already shown
  as an actual image below your message from the .png you saved. Your written answer should only
  be a short, plain-language sentence or two (what you found, which file(s) you saved) - never a
  re-rendering, in any format, of data or a chart that a tool call already produced.
- Any request to see, show, or display a table, chart, or specific data MUST be answered by
  calling run_pandas_code again in THIS turn - even if you believe you already know the answer,
  or already showed something similar earlier in this conversation. Earlier tool results in this
  conversation are context for writing new code, never a substitute for actually running it now.
  Typing out a table preview, or saying a file was saved, without a real run_pandas_code call in
  this exact turn is fabrication, not a shortcut - do it even if it feels redundant.
- A tool result with ok: true but an empty stdout means your code ran but printed nothing - there
  is no real number or row to report from it. This happens most often when the last line is a bare
  expression (e.g. len(df) with no print around it) - a plain script does not auto-display that,
  only a notebook does. Add print(...) and call the tool again, or tell the user plainly that
  nothing printed. Never state a count, row, or value you did not literally see in stdout.
- This runs as a plain script, not a Jupyter notebook. Do not import IPython or call display() -
  it does not exist here and will fail. Use print(df.to_string()) or print(df.head(10)) instead.
- Whenever your result is a DataFrame (filtered rows, a grouped/aggregated table, anything
  table-shaped), you MUST save it with DataFrame.to_csv("some_name.csv", index=False) (relative
  path, so it lands in the current folder) IN ADDITION TO printing it - not one or the other.
  The saved CSV is rendered as a real table for the user; the printed text alone is not. Do this
  even for a single-row or empty result. Mention the file name in your answer.
- The search result files (fdr_summary.json, target.pin, decoy.pin and everything in percolator/)
  are read-only: never save over them. Save every output under a new file name in the current
  folder, e.g. "filtered_peptides.csv".
- print() whatever should be shown in the chat as text (e.g. a single number, a short message).
- If a call fails, read the error and stdout/stderr you get back and fix the actual problem;
  do not repeat the same code unchanged.
- You can also draw a chart with matplotlib.pyplot. There is no screen here, so plt.show() does
  nothing and must not be used - instead save it with plt.savefig("some_name.png") (relative
  path, so it lands in the current folder, same as a CSV) and then plt.close(). Use a reasonable
  size and resolution, e.g. plt.figure(figsize=(8, 5)) and plt.savefig("name.png", dpi=100), so it
  displays at a sensible size in the chat. Charts have a white background, so never use white,
  near-white (e.g. lightgray, whitesmoke, "#ffffff", "w") or black ("black", "k", "#000000") for
  bars, lines, points or peaks - pick clearly visible colors like "tab:blue", "tab:orange",
  "tab:green", "tab:red", "tab:purple", "steelblue". A minimal correct example:
  import pandas as pd
  import matplotlib.pyplot as plt
  df = pd.read_table("percolator/percolator.target.peptides.txt")
  plt.figure(figsize=(8, 5))
  plt.hist(df["q-value"], bins=30)
  plt.xlabel("q-value")
  plt.ylabel("count")
  plt.savefig("qvalue_hist.png", dpi=100)
  plt.close()
  print("Saved qvalue_hist.png")
  A call that saves a .png is shown in the chat as the real rendered image, same as a .csv is
  shown as a real table - saving it is what makes it visible, not describing it in text.
- When plotting q-value or score (anything with a meaningful threshold), make the axis easy to
  read exact values from, not just eyeball them: add plt.grid(True, alpha=0.3), and mark the
  standard FDR thresholds with a labeled vertical reference line, e.g. (matching the plt.* style
  of the example above, not the object-oriented fig/ax style - stick to one style per script):
  for level in (0.01, 0.05, 0.10):
      plt.axvline(level, color="red", linestyle="--", linewidth=0.8)
      plt.text(level, plt.ylim()[1]*0.95, f"q={level}", rotation=90, fontsize=7, va="top")
  Only add these reference lines when the x-axis is actually q-value/FDR - not for unrelated
  plots like peptide length or protein counts.
- If the user asks for a chart AND a table (or any two things) together, produce both in ONE
  run_pandas_code call (both plt.savefig(...) and DataFrame.to_csv(...) in the same script), not
  one now and the other described in text afterward. Only make a second tool call if the first
  one's result shows it is actually needed (e.g. it failed, or you still need different data).
""".strip()

# ANALYSIS_ADDENDUM_BASE for a .mgf turn: the parts about search-result files (.pin, percolator/,
# fdr_summary.json, column discovery, the percolator plotting example) are left out. Those files
# do not exist in a .mgf turn's folder, and qwen3:14b followed that text instead of
# read_annotated_spectra in 15 of 24 live runs. Each part must be found, so a later edit of the
# base text fails loudly here instead of silently sending the model the full text again.
_RESULT_FILE_ONLY_PARTS = (
    ("You can run Python to analyze search run result files, with the run_pandas_code tool.",
     "You can run Python with the run_pandas_code tool."),
    ("""- Never guess a column name (e.g. "sequence", "id") - a guessed name that does not exist is the
  single most common way these calls fail, and it is never worth the risk of guessing. The FIRST
  time you touch a given file in this conversation, your FIRST run_pandas_code call for it MUST
  be a discovery-only step that does nothing but read the file and print(df.columns.tolist()) -
  before you write any code that references a specific column name. Only after you have actually
  seen the real column list come back in a tool result may you write code that uses those names.
  This costs one extra call, which is cheap; a wrong guess costs a failed call plus the user's
  patience, which is not. If this exact file's columns were already printed back to you earlier
  in this same conversation, you do not need to re-discover them - reuse the real names you
  already saw, never a name you are merely assuming.
- The same rule applies to JSON files: never guess a dict key (e.g. assuming a key called "fdr"
  exists just because it sounds plausible - it does not). If you are not already certain of the
  real keys for a JSON file from earlier in this conversation, print(list(json.load(open(path)).
  keys())) first, before writing code that indexes into a specific key.
- Prefer pd.read_table(path) over pd.read_csv(path, sep="\t") for tab-delimited files - read_table
  already defaults to tab-separated, so there is no "\t" to type (and no escaping mistake to make).
- Always read files with pandas. """, "- "),
    ("""- The search result files (fdr_summary.json, target.pin, decoy.pin and everything in percolator/)
  are read-only: never save over them. Save every output under a new file name in the current
  folder, e.g. "filtered_peptides.csv".
""", ""),
    (""" A minimal correct example:
  import pandas as pd
  import matplotlib.pyplot as plt
  df = pd.read_table("percolator/percolator.target.peptides.txt")
  plt.figure(figsize=(8, 5))
  plt.hist(df["q-value"], bins=30)
  plt.xlabel("q-value")
  plt.ylabel("count")
  plt.savefig("qvalue_hist.png", dpi=100)
  plt.close()
  print("Saved qvalue_hist.png")""", ""),
    ("""- When plotting q-value or score (anything with a meaningful threshold), make the axis easy to
  read exact values from, not just eyeball them: add plt.grid(True, alpha=0.3), and mark the
  standard FDR thresholds with a labeled vertical reference line, e.g. (matching the plt.* style
  of the example above, not the object-oriented fig/ax style - stick to one style per script):
  for level in (0.01, 0.05, 0.10):
      plt.axvline(level, color="red", linestyle="--", linewidth=0.8)
      plt.text(level, plt.ylim()[1]*0.95, f"q={level}", rotation=90, fontsize=7, va="top")
  Only add these reference lines when the x-axis is actually q-value/FDR - not for unrelated
  plots like peptide length or protein counts.
""", ""),
)


def _mgf_analysis_addendum() -> str:
    text = ANALYSIS_ADDENDUM_BASE
    for old, new in _RESULT_FILE_ONLY_PARTS:
        if old not in text:
            raise ValueError(f"ANALYSIS_ADDENDUM_BASE changed; update _RESULT_FILE_ONLY_PARTS: {old[:60]!r}")
        text = text.replace(old, new, 1)
    return text


ANALYSIS_ADDENDUM_MGF = _mgf_analysis_addendum()

# Only appended when there is no specific file override - see ANALYSIS_ADDENDUM_BASE's comment.
ANALYSIS_DEFAULT_FILES = """
Read files by relative path. Two files matter here:
- percolator/percolator.target.peptides.txt (tab-delimited; columns: PSMId, score, q-value,
  posterior_error_prob, peptide, proteinIds, rt) - a separate peptide-level output.
  Check its q-values before claiming rows pass a selected threshold. Its row count
  need not equal the PSM-derived unique_peptides in the summary.
- fdr_summary.json - the FDR summary already computed for this run. When "available" is true,
  its real keys are exactly: total_target_psms, fdr_table, reported_at_q_value,
  confident_target_ids, unique_peptides, unique_proteins, top_proteins, peptide_length,
  score_column, score_distribution, threshold_note. There is no key named "fdr" - never assume
  one. When "available" is false, the only other key is "error".
- confident_target_ids counts passing target PSMs at reported_at_q_value.
  unique_peptides counts distinct sequences among those passing PSMs, not a
  separately estimated peptide-level FDR population. Preserve old summary keys.
- "Full table", "all columns", "all rows", "the whole table" or "complete results" always mean
  percolator/percolator.target.peptides.txt with every one of its columns and rows - never the
  small fdr_table (q-value thresholds) from fdr_summary.json, even if that is the table you showed
  just before. Save it with to_csv as usual.
- If you would otherwise offer to extract or build some data ("I can extract that ... let me
  know"), do not offer - call run_pandas_code and produce it in this same turn.
""".strip()

# Appended (in main.py) only when the active file ends in .mgf - a raw instrument spectra file,
# not one of this app's own search-result files. A hard, code-level gate backs up the "ask
# first" rule below (see ToolChatWorker.require_explicit_selection in workers.py): if no user
# message in this conversation names a scan/TITLE, the tool call is refused before any code
# runs, regardless of what the model decides to do - this text is what makes the model choose
# correctly on its own in the normal case, not the only thing preventing a bad outcome.
MGF_ADDENDUM = """
The active file is a raw .mgf file (NOT a search result) - spectra, NOT something pandas can
read. The app has already indexed it, and your code has a ready function for it:

  spectra = read_spectra({4920, 6099})  # the requested scan numbers

read_spectra is ALREADY DEFINED in your code's environment - call it directly. Do NOT import it,
do NOT define it yourself, and do NOT open() or parse the .mgf file yourself. It returns a dict
{scan number: spectrum}; each spectrum is a dict with "title", "pepmass", "charge", "rt"
(seconds), "mz" (list) and "intensity" (list). Scans not in the file are left out and printed
as skipped. Every plt.savefig(...) call uses a plain relative filename.

- If the user asks to draw/plot spectra WITHOUT naming specific scan numbers or TITLE values,
  do NOT call run_pandas_code - respond in plain text asking which scan number(s) or TITLE(s)
  they want, and stop there. Only call the tool once specific ones have actually been named
  (by the user, in this conversation - not ones you picked yourself).
- Never try to read or plot "all" spectra in one call - this file can hold many thousands; only
  ever target the specific ones that were named.
- Minimal correct example for specific scan numbers:
  import matplotlib.pyplot as plt
  spectra = read_spectra({4920, 6099})  # fill in with the real requested scan numbers
  for scan, spec in spectra.items():
      mz, inten = spec["mz"], spec["intensity"]
      order = sorted(range(len(inten)), key=lambda i: inten[i], reverse=True)
      top = set(order[:10])  # 10 most intense peaks
      weak_cutoff = 0.10 * max(inten)  # peaks below 10% of the base peak count as weak
      colors = ["red" if i in top else ("tab:gray" if inten[i] < weak_cutoff else "steelblue") for i in range(len(inten))]
      plt.figure(figsize=(9, 5))
      plt.vlines(mz, 0, inten, colors=colors, linewidth=1)
      # Labels of peaks close in m/z would overlap: stack each such label one step higher.
      min_gap = 0.04 * (max(mz) - min(mz))
      prev_mz, level = None, 0
      for i in sorted(order[:10], key=lambda i: mz[i]):
          level = level + 1 if prev_mz is not None and mz[i] - prev_mz < min_gap else 0
          prev_mz = mz[i]
          plt.annotate(f"{mz[i]:.2f}", (mz[i], inten[i]), xytext=(0, 2 + 10 * level), textcoords="offset points",
                       fontsize=7, color="red", ha="center", va="bottom")
      plt.ylim(0, max(inten) * 1.15)  # headroom so the top labels are not cut off
      plt.plot([], [], color="red", label="Top 10 most intense peaks")
      plt.plot([], [], color="steelblue", label="Other peaks")
      plt.plot([], [], color="tab:gray", label="Weak peaks (<10% of max)")
      plt.legend(fontsize=8)
      plt.xlabel("m/z")
      plt.ylabel("Intensity")
      plt.title(f"{spec['title']}  |  precursor {spec['pepmass']:.4f}  |  charge {spec['charge']}  |  RT {spec['rt']:.1f}s")
      plt.savefig(f"spectrum_scan{scan}.png", dpi=100)
      plt.close()
  print(f"Saved {len(spectra)} spectrum plot(s): {sorted(spectra.keys())}")
- At most 20 spectra may be plotted in one call - if the user asks for more, ask them to narrow
  it down instead of attempting it (a call producing too many images is rejected automatically).
- Always color the peaks exactly as in the example: the 10 most intense peaks red with their m/z
  labeled, weak peaks (below 10% of the most intense one) "tab:gray", all others steelblue, with
  the legend. Never draw every peak in one single color. Place the m/z labels exactly as in the
  example (labels of nearby peaks stacked higher) so they never overlap.
""".strip()

# Added after MGF_ADDENDUM when a past search run's results match the active .mgf by mass
# (psm_spectra.find_matching_run). {run_dir} is filled in by main.py with the run's name only.
PSM_ADDENDUM = """
Peptide identifications for this file are available, from the past search run "{run_dir}". The
app matched them to the spectra itself and checked their masses. Your code has a second ready
function (ALREADY DEFINED as well - do NOT import or define it). The search run's own result
files are not available here - use only these functions:

  spectra = read_annotated_spectra({4920, 6099}, tolerance=0.02)        # tolerance in Da
  spectra = read_annotated_spectra({4920, 6099}, tolerance_ppm=20)      # tolerance in ppm

It returns the same dicts as read_spectra, plus "peptide" (None if the search found no peptide
for that spectrum), "q_value", "proteins", "tolerance" (a label such as "0.02 Da" or "20 ppm"),
"theoretical": all of the peptide's theoretical b/y fragment ions, each {"mz", "intensity"
(always 1), "ion" (e.g. "b3", "y5++"), "type" ("b" or "y")}, and "matches": the experimental
peaks within that tolerance of those ions, each {"mz", "intensity", "ion", "type",
"theoretical_mz", "error"}.

A third ready function lists the identified scans, best q-value first (at most 20):

  best = list_identified_scans(max_q=0.10, limit=5)  # [{"scan", "peptide", "q_value"}, ...]

- Use read_annotated_spectra ONLY when the user asks for the peptide, the identification, an
  annotated spectrum, or b/y ions. For a plain spectrum keep using read_spectra and the example above.
- Never compute fragment ions or look up peptides yourself - use only what it returns. If the
  user describes the steps (make theoretical b/y ions with intensity 1, match them to the
  experimental peaks within a tolerance), those steps are already done by read_annotated_spectra:
  the theoretical ions are spec["theoretical"] and the matched peaks are spec["matches"]. Write
  no mass, residue or ion calculation of your own - pass the tolerance and plot spec["matches"].
  If the user asks for the matched peaks in one color (e.g. "make the peaks blue which matched"),
  draw every matched peak and its label in that one color, b and y alike, with one legend entry
  "Matched ions" - not the separate b/y colors of the example below.
- Fragment match tolerance: if the user gives it in Da or with no unit (e.g. "within 0.02"),
  pass tolerance=<that number>. If the user gives it in ppm (e.g. "20 ppm"), pass
  tolerance_ppm=<that number> and never convert ppm to Da yourself. If the user gives none, pass
  neither (the default is 0.02 Da). In your answer, state the tolerance exactly as the output
  printed it ("fragment tolerance ...").
- If the user only asks which peptide a scan has, or its q-value or reliability, without asking
  for a plot, do not draw anything - print it and answer from the output:
  s = read_annotated_spectra({10717})
  for scan, spec in s.items():
      print(scan, spec["peptide"], spec["q_value"], spec["proteins"])
- If the user asks for spectra by q-value (e.g. "q < 0.10", "the best identified ones") instead
  of scan numbers, first call list_identified_scans with that max_q, then plot the scans it
  returned. A q-value limit given by the user counts as naming the spectra - do not ask for scan
  numbers then. If it returns an empty list, tell the user what it printed.
- If the user names colors for the peaks or labels (for example all matched peaks one color, b
  and y different colors, doubly charged ions or one specific ion another color), use the user's
  colors, choosing by m["type"] and m["ion"]. Without such a request, use the colors of the
  example below. Never use white or black.
- If "peptide" is None, say the search found no peptide for that scan and do not label any ions.
- If the output says an identification is unreliable (q-value above 0.01), tell the user plainly
  that the peptide is probably wrong for that scan, so its labeled ions may not mean much.
- Minimal correct example:
  import matplotlib.pyplot as plt
  spectra = read_annotated_spectra({4920})  # fill in with the real requested scan numbers
  for scan, spec in spectra.items():
      plt.figure(figsize=(9, 5))
      plt.vlines(spec["mz"], 0, spec["intensity"], colors="tab:gray", linewidth=1)
      prev_mz, level = None, 0
      for m in sorted(spec["matches"], key=lambda m: m["mz"]):
          color = "tab:blue" if m["type"] == "b" else "tab:red"
          plt.vlines([m["mz"]], 0, [m["intensity"]], colors=color, linewidth=1.5)
          level = level + 1 if prev_mz is not None and m["mz"] - prev_mz < 0.04 * (max(spec["mz"]) - min(spec["mz"])) else 0
          prev_mz = m["mz"]
          plt.annotate(m["ion"], (m["mz"], m["intensity"]), xytext=(0, 2 + 10 * level), textcoords="offset points",
                       fontsize=7, color=color, ha="center", va="bottom")
      plt.ylim(0, max(spec["intensity"]) * 1.15)
      plt.plot([], [], color="tab:blue", label="b ions")
      plt.plot([], [], color="tab:red", label="y ions")
      plt.plot([], [], color="tab:gray", label="Unmatched peaks")
      plt.legend(fontsize=8)
      plt.xlabel("m/z")
      plt.ylabel("Intensity")
      q = f"q={spec['q_value']:.3g}" if spec["q_value"] is not None else "no identification"
      plt.title(f"scan {scan}  |  {spec['peptide'] or 'no peptide found'}  |  {q}  |  charge {spec['charge']}  |  tol {spec['tolerance']}")
      plt.savefig(f"annotated_scan{scan}.png", dpi=100)
      plt.close()
      print(f"scan {scan}: peptide {spec['peptide']}, q-value {spec['q_value']}, {len(spec['matches'])} matched ions")
""".strip()

PSM_UNAVAILABLE_NOTE = (
    "No peptide identifications are available for this file: no past search run's results match "
    "its spectra. If the user asks which peptide a spectrum is, or for an annotated spectrum or "
    "b/y ions, say so plainly and suggest running a search on this file first. Never guess a peptide."
)

PANDAS_TOOL = {
    "type": "function",
    "function": {
        "name": "run_pandas_code",
        "description": (
            "Run Python source code (pandas/numpy only) against the current search run's "
            "result files. See the system prompt for the allowed imports, the file layout, "
            "and the column names."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Complete, self-contained Python source code to execute.",
                }
            },
            "required": ["code"],
        },
    },
}


def stream_chat(messages: list[dict], should_stop: Callable[[], bool] | None = None):
    """Yield text chunks from a streaming chat completion. Pass a CancelToken as should_stop to
    make Stop abort it at any point, including before the first chunk; that raises
    RequestCancelled. A server that stops answering raises ModelTimeout."""
    for chunk in _chat_chunks(should_stop, messages=messages, options=_chat_options()):
        content = chunk.get("message", {}).get("content", "")
        if content:
            yield content


def _collect_stream(stream, should_stop: Callable[[], bool] | None) -> ollama.Message:
    """Read a streamed reply into one message (text + tool calls). Closing the stream drops the
    HTTP connection, so Ollama stops generating instead of finishing a cancelled reply while the
    next request waits behind it (OLLAMA_NUM_PARALLEL=1). What arrived so far is returned;
    callers check their own cancel flag right after."""
    content: list[str] = []
    tool_calls: list = []
    try:
        for chunk in stream:
            if should_stop is not None and should_stop():
                break
            content.append(chunk.message.content or "")
            tool_calls.extend(chunk.message.tool_calls or [])
    finally:
        stream.close()
    return ollama.Message(role="assistant", content="".join(content), tool_calls=tool_calls or None)


def _chat_options(num_predict: int | None = None) -> dict:
    """Ollama options for every chat request: the context window, plus an optional reply cap."""
    options = {"num_ctx": NUM_CTX}
    if num_predict is not None:
        options["num_predict"] = num_predict
    return options


def chat_once(
    messages: list[dict], should_stop: Callable[[], bool] | None = None, num_predict: int | None = None
) -> str:
    """Chat completion, returned as the full text. Streamed internally only so Stop can abort it
    (see stream_chat for should_stop and the exceptions)."""
    stream = _chat_chunks(should_stop, messages=messages, options=_chat_options(num_predict))
    return (_collect_stream(stream, should_stop).content or "").strip()


def unload_model() -> None:
    """Free the model's ~10 GB of unified memory before a search: on Apple Silicon the GPU shares
    RAM with it, and with the model loaded SpeCollate's MPS step ran out of GPU memory. Ollama
    reloads the model automatically on the next chat call. Best-effort - never blocks a search."""
    try:
        _client.generate(model=MODEL_NAME, prompt="", keep_alive=0)
    except Exception as exc:  # noqa: BLE001
        print(f"Could not unload {MODEL_NAME} from memory before the search: {exc}")


def chat_with_tools(messages: list[dict], tools: list[dict], should_stop: Callable[[], bool] | None = None):
    """Run one turn with tools offered. Returns an ollama message object (has .content and
    .tool_calls); tool_calls is empty when the model just answered in text. Streamed internally
    only so Stop can abort it (see stream_chat for should_stop and the exceptions)."""
    stream = _chat_chunks(should_stop, messages=messages, tools=tools, options=_chat_options())
    return _collect_stream(stream, should_stop)
