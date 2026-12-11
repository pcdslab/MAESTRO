"""Peptide matches (PSMs) for the spectra of an .mgf, and the read_annotated_spectra() sandbox helper.

Search results do not name spectra by scan number. The .pin ScanNr is the 0-based position of
the spectrum among the .mgf blocks SpeCollate kept - it skips blocks with fewer than
MIN_PEAKS peaks (specollate/src/snapsearch/preprocess.py). Percolator's PSMId is the .pin
SpecId. Checked on a real run: every .pin row's ExpMass matched its block's precursor mass.

A result is only used for a spectrum after its masses agree: neutral mass
(PEPMASS - proton) * charge, as SpeCollate computes it, against the .pin ExpMass. Results of
another .mgf are never matched to this one - whole runs whose masses do not agree are skipped.
"""

import csv
import hashlib
import json
import os
from pathlib import Path

from proteomics_assistant.core import paths, run_history
from proteomics_assistant.sandbox import mgf_spectra

MIN_PEAKS = 10  # SpeCollate drops spectra with fewer peaks before numbering them
PROTON = 1.00727647  # specollate/src/snapconfig/config.py PROTON
MASS_TOLERANCE_DA = 0.02  # ExpMass is written rounded to 0.01 Da
RUN_CHECK_ROWS = 200  # .pin rows checked to decide whether a run belongs to this .mgf
RUN_MATCH_FRACTION = 0.95

PIN_NAME = "target.pin"
PSMS_NAME = str(Path("percolator") / "percolator.target.psms.txt")


def _kept_blocks(mgf_path: str | Path) -> list[list]:
    return [b for b in mgf_spectra.blocks(mgf_path) if b[3] >= MIN_PEAKS and b[1] is not None and b[2]]


def _mass_matches(block: list, exp_mass: str) -> bool:
    try:
        return abs((block[1] - PROTON) * block[2] - float(exp_mass)) <= MASS_TOLERANCE_DA
    except (TypeError, ValueError):
        return False


def _block_for(kept: list[list], scan_nr: str) -> list | None:
    try:
        position = int(scan_nr)
    except (TypeError, ValueError):
        return None
    return kept[position] if 0 <= position < len(kept) else None


def _run_matches(run_dir: Path, kept: list[list]) -> bool:
    """Whether the first .pin rows of run_dir agree in mass with this .mgf's spectra."""
    checked = matched = 0
    try:
        with open(run_dir / PIN_NAME, encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f, delimiter="\t"):
                block = _block_for(kept, row.get("ScanNr"))
                checked += 1
                matched += block is not None and _mass_matches(block, row.get("ExpMass"))
                if checked >= RUN_CHECK_ROWS:
                    break
    except (OSError, UnicodeError, csv.Error):
        return False
    return checked > 0 and matched >= RUN_MATCH_FRACTION * checked


def find_matching_run(mgf_path: str | Path) -> Path | None:
    """Newest past search run whose results belong to this .mgf (by mass), or None."""
    kept = _kept_blocks(mgf_path)
    for entry in run_history.list_recent_runs():
        if (entry.run_dir / PIN_NAME).is_file() and (entry.run_dir / PSMS_NAME).is_file():
            if _run_matches(entry.run_dir, kept):
                return entry.run_dir
    return None


def _build_table(mgf_path: str | Path, run_dir: Path) -> tuple[dict, int]:
    """({scan: psm}, number of PSMs dropped because their mass did not match the spectrum)."""
    kept = _kept_blocks(mgf_path)
    with open(run_dir / PIN_NAME, encoding="utf-8", newline="") as f:
        pin = {row["SpecId"]: row for row in csv.DictReader(f, delimiter="\t")}
    table: dict[int, dict] = {}
    mismatched = 0
    with open(run_dir / PSMS_NAME, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            pin_row = pin.get(row.get("PSMId"))
            block = _block_for(kept, pin_row["ScanNr"]) if pin_row else None
            if block is None or block[0] is None or not _mass_matches(block, pin_row["ExpMass"]):
                mismatched += 1
                continue
            table.setdefault(block[0], {
                "peptide": row["peptide"],
                "q_value": float(row["q-value"]),
                "score": float(row["score"]),
                "psm_id": row["PSMId"],
                "proteins": row.get("proteinIds") or "",
            })
    return table, mismatched


def ensure_psm_file(mgf_path: str | Path) -> tuple[Path, Path] | None:
    """(psm file for the sandbox, run dir it came from), or None when no past run matches.
    Rebuilt when the .mgf or the run's result files changed."""
    run_dir = find_matching_run(mgf_path)
    if run_dir is None:
        return None
    stamps = [os.stat(p).st_mtime_ns for p in (mgf_path, run_dir / PIN_NAME, run_dir / PSMS_NAME)]
    key = f"{os.path.realpath(mgf_path)}\n{os.path.realpath(run_dir)}"
    psm_path = paths.cache_dir() / "psm_index" / f"{hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]}.json"
    try:
        saved = json.loads(psm_path.read_text(encoding="utf-8"))
        if saved["stamps"] == stamps:
            return psm_path, run_dir
    except (OSError, ValueError, KeyError, TypeError):
        pass
    table, mismatched = _build_table(mgf_path, run_dir)
    psm_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = psm_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"stamps": stamps, "run_dir": str(run_dir), "mismatched": mismatched,
                               "psms": {str(scan): psm for scan, psm in table.items()}}), encoding="utf-8")
    os.replace(tmp, psm_path)
    return psm_path, run_dir


# Appended to mgf_spectra's prelude (it uses read_spectra). Self-contained, stdlib only.
_READ_ANNOTATED_SOURCE = '''
_RESIDUE_MASS = {"G": 57.02146, "A": 71.03711, "S": 87.03203, "P": 97.05276, "V": 99.06841,
                 "T": 101.04768, "C": 103.00919, "L": 113.08406, "I": 113.08406, "N": 114.04293,
                 "D": 115.02694, "Q": 128.05858, "K": 128.09496, "E": 129.04259, "M": 131.04049,
                 "H": 137.05891, "F": 147.06841, "R": 156.10111, "Y": 163.06333, "W": 186.07931}
_PROTON_MASS = 1.00727647
_WATER_MASS = 18.0105647
_FRAGMENT_TOLERANCE_DA = 0.02
# Outside these, a Da value is almost surely ppm passed as Da (20) or ppm converted wrong (2e-05).
_MIN_TOLERANCE_DA = 0.001
_MAX_TOLERANCE_DA = 1.0
_MAX_TOLERANCE_PPM = 200
_UNRELIABLE_Q = 0.01
_MAX_LISTED_SCANS = 20


def _check_number(name, value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low < value <= high:
        raise ValueError(f"{name} must be a number above {low} and at most {high}, got {value!r}")


def _load_psms():
    import json as _json
    with open(_PSM_PATH, encoding="utf-8") as _f:
        return _json.load(_f)["psms"]


def _residue_masses(peptide):
    """Residue masses of e.g. "C[57.02146]FIVGK" (a bracketed number is added to the residue before it)."""
    import re as _re
    parts = _re.findall(r"([A-Z])((?:\\[[-+]?[0-9.]+\\])*)", peptide)
    if "".join(aa + mods for aa, mods in parts) != peptide:
        raise ValueError(f"unsupported peptide notation: {peptide}")
    return [_RESIDUE_MASS[aa] + sum(float(m) for m in _re.findall(r"[-+]?[0-9.]+", mods)) for aa, mods in parts]


def _tolerance_window(tolerance, tolerance_ppm):
    """(function giving the Da window for an ion m/z, label such as "0.02 Da" or "20 ppm")."""
    if tolerance is not None and tolerance_ppm is not None:
        raise ValueError("pass either tolerance (Da) or tolerance_ppm, not both")
    if tolerance_ppm is not None:
        _check_number("tolerance_ppm", tolerance_ppm, 0, _MAX_TOLERANCE_PPM)
        return (lambda mz: mz * tolerance_ppm / 1e6), f"{tolerance_ppm:g} ppm"
    if tolerance is None:
        tolerance = _FRAGMENT_TOLERANCE_DA
    _check_number("tolerance (in Da)", tolerance, 0, _MAX_TOLERANCE_DA)
    if tolerance < _MIN_TOLERANCE_DA:
        raise ValueError(f"tolerance is in Da and must be at least {_MIN_TOLERANCE_DA}, got {tolerance!r}; "
                         "for a tolerance in ppm pass tolerance_ppm=<the ppm number> instead")
    return (lambda mz: tolerance), f"{tolerance:g} Da"


def read_annotated_spectra(scans, tolerance=None, tolerance_ppm=None):
    """read_spectra(scans), plus the search result for each spectrum: "peptide" (None if the
    search found none), "q_value", "proteins", "tolerance" (label, e.g. "0.02 Da" or "20 ppm"),
    "theoretical" - all of the peptide's b/y fragment ions: [{"mz", "intensity" (always 1), "ion"
    (e.g. "b3", "y5++"), "type" ("b"/"y")}], and "matches" - the spectrum peaks within the
    tolerance of those ions: [{"mz", "intensity", "ion", "type", "theoretical_mz", "error"
    (mz - theoretical_mz, Da)}]. tolerance is in Da (default 0.02); tolerance_ppm is relative to
    each ion's m/z. Give at most one of them."""
    window, label = _tolerance_window(tolerance, tolerance_ppm)
    _psms = _load_psms()
    spectra = read_spectra(scans)
    print(f"read_annotated_spectra: fragment tolerance {label}")
    without, unreliable = [], []
    for scan, spec in spectra.items():
        psm = _psms.get(str(scan))
        spec.update(peptide=None, q_value=None, proteins=None, tolerance=label, theoretical=[], matches=[])
        if psm is None:
            without.append(scan)
            continue
        spec.update(peptide=psm["peptide"], q_value=psm["q_value"], proteins=psm["proteins"])
        if psm["q_value"] > _UNRELIABLE_Q:
            unreliable.append(scan)
        residues = _residue_masses(psm["peptide"])
        charge_digits = "".join(ch for ch in (spec["charge"] or "") if ch.isdigit())
        fragment_charges = [1, 2] if charge_digits and int(charge_digits) >= 3 else [1]
        for i in range(1, len(residues)):
            b_mass, y_mass = sum(residues[:i]), sum(residues[len(residues) - i:]) + _WATER_MASS
            for kind, neutral in (("b", b_mass), ("y", y_mass)):
                for z in fragment_charges:
                    target = (neutral + z * _PROTON_MASS) / z
                    ion = f"{kind}{i}" + "+" * (z - 1) * 2
                    spec["theoretical"].append({"mz": round(target, 5), "intensity": 1, "ion": ion, "type": kind})
                    near = [k for k, mz in enumerate(spec["mz"]) if abs(mz - target) <= window(target)]
                    if near:
                        k = min(near, key=lambda k: abs(spec["mz"][k] - target))
                        spec["matches"].append({"mz": spec["mz"][k], "intensity": spec["intensity"][k],
                                                "ion": ion, "type": kind,
                                                "theoretical_mz": round(target, 5),
                                                "error": round(spec["mz"][k] - target, 5)})
    if without:
        print(f"read_annotated_spectra: the search found no peptide for these scans: {without}")
    if unreliable:
        print(f"read_annotated_spectra: identification unreliable (q-value above {_UNRELIABLE_Q}), "
              f"the peptide is probably wrong for these scans: {unreliable}")
    return spectra


def list_identified_scans(max_q=0.01, limit=_MAX_LISTED_SCANS):
    """Scans whose peptide has q-value <= max_q, best first, at most `limit` (<= 20):
    [{"scan", "peptide", "q_value"}]."""
    _check_number("max_q", max_q, 0, 1)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_LISTED_SCANS:
        raise ValueError(f"limit must be a whole number from 1 to {_MAX_LISTED_SCANS}, got {limit!r}")
    _psms = _load_psms()
    if not _psms:
        print("list_identified_scans: the search results have no peptides at all")
        return []
    found = sorted(((p["q_value"], -p["score"], int(s), p["peptide"]) for s, p in _psms.items()
                    if p["q_value"] <= max_q))
    if not found:
        print(f"list_identified_scans: no scans with q-value <= {max_q}; the lowest q-value in "
              f"these results is {min(p['q_value'] for p in _psms.values())}")
        return []
    print(f"list_identified_scans: {len(found)} scans with q-value <= {max_q}; returning the best {min(limit, len(found))}")
    return [{"scan": scan, "peptide": peptide, "q_value": q} for q, _, scan, peptide in found[:limit]]
'''


def sandbox_prelude(psm_path: str | Path) -> str:
    """Defines read_annotated_spectra(scans, tolerance) and list_identified_scans(max_q, limit);
    put after mgf_spectra.sandbox_prelude."""
    return f"_PSM_PATH = {str(psm_path)!r}\n{_READ_ANNOTATED_SOURCE}"
