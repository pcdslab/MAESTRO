"""Percolator FDR analysis of SpeCollate's target.pin / decoy.pin, via the Crux toolkit.

Percolator trains a semi-supervised SVM on all PIN features at once (SNAP,
deltCn, charge state, mass error, peptide length, ...), then assigns q-values
to its combined discriminant score by target-decoy competition. Those q-values
are the FDR numbers we report. The SVM itself runs inside the external `crux`
binary; this module only launches it and summarizes the tab-delimited output.

The crux binary comes from the `crux_bin` argument if given; otherwise
crux_manager finds one, or downloads it on first use.

Every failure (missing binary, crash, unreadable output) comes back as
{"available": False, "error": ...} instead of raising, so the search result
still reaches the user.
"""

from __future__ import annotations

import csv
import re
import signal
import statistics
import subprocess
from collections import deque
from pathlib import Path

from proteomics_assistant.core import processes
from proteomics_assistant.search.crux_manager import ensure_crux, forget_confirmed

# FDR thresholds, strictest first. The summary reports at the strictest one
# that has any PSMs, and says so when it had to fall back to a looser one.
FDR_LEVELS = (0.01, 0.05, 0.10)
TOP_PROTEIN_COUNT = 15

_REQUIRED_COLUMNS = {"score", "q-value", "peptide", "proteinIds"}
_MODIFICATION = re.compile(r"\[[^\]]*\]")  # e.g. "C[57.02146]" -> "C"
_PROTEIN_SEPARATOR = re.compile(r"[,;]")

# The crux process while one runs, so quitting the app mid-search can stop it (kill_running_crux).
_running_process: subprocess.Popen | None = None


def _failure(reason: str) -> dict:
    return {"available": False, "error": reason}


def _describe_failure(returncode: int, output: str) -> str:
    if returncode < 0:
        # Python reports a signal death as a negative return code (e.g. -11 = SIGSEGV).
        try:
            name = signal.Signals(-returncode).name
        except ValueError:
            name = f"signal {-returncode}"
        return f"crux percolator was killed by {name}."
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    detail = next((line for line in lines if line.startswith("FATAL")), lines[-1] if lines else "no output")
    return f"crux percolator exited with code {returncode}: {detail}"


def _read_psms(path: Path) -> list[dict]:
    """Parse a Crux tab-delimited PSM file by header name, not fixed column position."""
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t")
        missing = _REQUIRED_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name} is missing columns {sorted(missing)}")
        return [
            {
                "score": float(row["score"]),
                "q": float(row["q-value"]),
                "peptide": _MODIFICATION.sub("", row["peptide"]),
                "proteins": [p.strip() for p in _PROTEIN_SEPARATOR.split(row["proteinIds"]) if p.strip()],
            }
            for row in reader
        ]


def _score_stats(scores: list[float]) -> dict:
    """mean/median/min/max, rounded for readability. None values if empty."""
    if not scores:
        return {"mean": None, "median": None, "min": None, "max": None}
    return {
        "mean": round(statistics.mean(scores), 4),
        "median": round(statistics.median(scores), 4),
        "min": round(min(scores), 4),
        "max": round(max(scores), 4),
    }


def _summarize(target_psms: list[dict], decoy_scores: list[float]) -> dict:
    """Keep the saved schema: confident_target_ids counts passing target PSMs at
    reported_at_q_value; unique_peptides counts distinct sequences among those PSMs,
    not a separately estimated peptide-level FDR population.
    """
    fdr_table = [
        {"q_value": level, "confident_target_ids": sum(1 for p in target_psms if p["q"] <= level)}
        for level in FDR_LEVELS
    ]
    reported = next((row["q_value"] for row in fdr_table if row["confident_target_ids"] > 0), None)

    threshold_note = None
    if reported is None:
        threshold_note = "No PSMs passed any FDR threshold (q <= 0.10)."
    elif reported != FDR_LEVELS[0]:
        threshold_note = (
            f"No PSMs passed the strictest threshold (q <= {FDR_LEVELS[0]:g}); "
            f"the figures below use the loosest level that has results, q <= {reported:g}."
        )

    confident = [p for p in target_psms if reported is not None and p["q"] <= reported]
    unique_peptides = {p["peptide"] for p in confident}

    protein_counts: dict[str, int] = {}
    for psm in confident:
        for protein in psm["proteins"]:
            protein_counts[protein] = protein_counts.get(protein, 0) + 1
    top_proteins = sorted(protein_counts.items(), key=lambda kv: -kv[1])[:TOP_PROTEIN_COUNT]

    lengths = [len(p["peptide"]) for p in confident]

    return {
        "available": True,
        "total_target_psms": len(target_psms),
        "fdr_table": fdr_table,
        "reported_at_q_value": reported,
        "confident_target_ids": len(confident),
        "unique_peptides": len(unique_peptides),
        "unique_proteins": len(protein_counts),
        "top_proteins": [{"protein": protein, "psm_count": count} for protein, count in top_proteins],
        "peptide_length": {
            "min": min(lengths) if lengths else None,
            "max": max(lengths) if lengths else None,
            "mean": round(statistics.mean(lengths), 1) if lengths else None,
        },
        "score_column": "percolator score (SVM discriminant, not raw SNAP)",
        "score_distribution": {
            "target": _score_stats([p["score"] for p in target_psms]),
            "decoy": _score_stats(decoy_scores),
        },
        "threshold_note": threshold_note,
    }


def kill_running_crux() -> None:
    """Stop the crux process of a running FDR step, if any (called from the UI thread on quit).
    The launcher script execs arch, which execs crux, so the handle's PID is crux itself."""
    process = _running_process
    if process is None or process.poll() is not None:
        return
    processes.terminate_then_kill(process, grace=2, kill_wait=2)


def run_percolator(target_pin: str, decoy_pin: str, output_dir: str, crux_bin: str | None = None) -> dict:
    """Run Percolator on a target/decoy PIN pair and return a JSON-serializable summary."""
    if crux_bin is None:
        try:
            binary = ensure_crux(log=print)
        except (RuntimeError, OSError) as exc:  # includes urllib network errors
            return _failure(f"Crux is not available: {exc}")
    else:
        binary = crux_bin
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    global _running_process
    command = [binary, "percolator", target_pin, decoy_pin, "--overwrite", "T", "--output-dir", str(out)]
    try:
        process = subprocess.Popen(  # noqa: S603
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
        )
    except FileNotFoundError:
        forget_confirmed()
        return _failure(f"crux binary not found at '{binary}'. Set CRUX_BIN or put crux on PATH.")
    except OSError as exc:
        forget_confirmed()
        return _failure(f"could not launch crux: {exc}")

    _running_process = process
    try:
        # Echo crux's output as it arrives so the chat log shows progress, and keep
        # the last lines in case the run fails.
        recent_lines: deque[str] = deque(maxlen=40)
        for line in process.stdout:
            print(line, end="", flush=True)
            recent_lines.append(line)
        returncode = process.wait()
    finally:
        _running_process = None

    if returncode != 0:
        # Could be the data, could be the binary: either way the next FDR run checks crux again.
        forget_confirmed()
        return _failure(_describe_failure(returncode, "".join(recent_lines)))

    try:
        target_psms = _read_psms(out / "percolator.target.psms.txt")
        decoy_scores = [p["score"] for p in _read_psms(out / "percolator.decoy.psms.txt")]
    except (OSError, ValueError) as exc:
        return _failure(f"could not read percolator output: {exc}")

    return _summarize(target_psms, decoy_scores)


# ---------------------------------------------------------------------------
# What actually gets handed to Qwen
# ---------------------------------------------------------------------------
# Static text, defined once. The only per-run input is the dict returned by
# run_percolator(), passed as compact JSON.

PERCOLATOR_GLOSSARY = """
Reference for how the q-values in the summary were produced (for your own
understanding only; do not paste this back to the user, use it to phrase your
own plain-language explanation):

- The FDR numbers come from Percolator, run through the Crux toolkit. Percolator
  trains a semi-supervised SVM on all the features in the target/decoy PIN files
  together (SNAP score, delta scores, charge state, mass error, peptide length,
  and so on), then ranks every candidate PSM by the SVM's combined score.
- PSM: one candidate peptide match for one spectrum. confident_target_ids is the
  number of passing target PSMs at reported_at_q_value, NOT distinct peptides.
- unique_peptides: distinct peptide sequences among those passing PSMs. This is
  not a separately computed peptide-level FDR estimate.
- q-value: the estimated false discovery rate if you accept every PSM at or
  above that score. q <= 0.01 means about 1 in 100 of the accepted PSMs is
  expected to be a false match. Explain it with a concrete analogy, not jargon.
- fdr_table: how many target PSMs pass each threshold. The stricter the
  threshold, the fewer PSMs pass.
- score_distribution: Percolator's combined score for target PSMs versus decoy
  PSMs (mean, median, min, max). If target and decoy numbers are close, the
  search could not separate real matches from random ones on this data. That
  alone explains a low or zero confident count, regardless of dataset size.
- The Percolator score is an SVM score, not the raw SNAP score. Never describe
  it as SNAP.
""".strip()


RESULT_EXPLAIN_SYSTEM_PROMPT = """
You explain SpeCollate proteomics search results to a non-specialist user in
plain, friendly language. You receive a JSON summary that has ALREADY been
computed deterministically by Percolator (FDR/q-values, PSM counts). You must:

1. Use ONLY the numbers in the JSON summary. Never invent a number, protein
   name, or peptide that is not present in it.
2. Never confuse PSM counts with distinct peptide counts. confident_target_ids
   is the number of passing target PSMs at reported_at_q_value. Lead with
   "N peptide-spectrum matches passed the Q% PSM-level FDR threshold".
   total_target_psms and fdr_table counts are also PSMs. unique_peptides counts
   distinct sequences among the passing PSMs, not peptides at a separately
   estimated peptide-level FDR. Preserve this distinction for older summaries too.
3. If summary.available is false, say plainly that the reliable FDR estimate is
   not available for this run because Percolator did not run, and give the
   error text in plain terms. Do not substitute any other numbers for it, and
   do not present raw search counts as confident identifications.
4. Use fdr_table to check the count at the strictest threshold (q <= 0.01).
   If it is zero, say so directly. confident_target_ids belongs to
   reported_at_q_value, which may be looser or null when no PSMs passed.
   If threshold_note names a looser level that did produce results,
   name that level and say clearly that it is a weaker result, not an
   equivalent one.
5. If score_distribution's target and decoy values are close together, say in
   one plain sentence that the search struggled to separate real matches from
   random ones on this data. Do not alarm the user; this is diagnostic.
6. If asked what a term means (FDR, decoy, q-value, PSM, SVM), explain it
   briefly and concretely; do not assume proteomics background.
7. Keep the explanation short by default. Go into charge, length, or protein
   detail only if the user asks for it.

If the JSON result has `success: false` or is missing the `fdr_analysis`
section, there is no FDR data to analyze: explain the run's success, device,
execution_time, and error fields instead, in plain terms, and do not invent
identification numbers.

Never perform your own FDR, scoring, or statistical calculations. The summary
you are given is the only source of truth for numbers.
""".strip()
