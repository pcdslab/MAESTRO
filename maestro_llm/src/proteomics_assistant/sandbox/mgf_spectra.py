"""Scan index of a raw .mgf file, and the read_spectra() helper the model's sandbox code calls.

The model used to parse .mgf files itself and sometimes got the scan number wrong (it looked
for "scan=<n>" in TPP titles like "run.7848.7848.3"): its code ran "successfully" and plotted
nothing. Now the app indexes the file once (scan number -> byte offset of its BEGIN IONS line)
and the sandbox gets a ready read_spectra(scans) that seeks straight to those blocks.

The index lives in the app's cache folder; the sandbox may only read it (see main.py read_paths).
"""

import hashlib
import json
import os
import re
from pathlib import Path

from proteomics_assistant.core import paths

_SCANS_VALUE = re.compile(r"\d+")  # "1547", or "1234-1236" (a range: its first number)
_TPP_TITLE = re.compile(r"\S*\.(\d+)\.(\d+)\.\d+(?:\s|$)")  # <run>.<scan>.<scan>.<charge>
_TITLE_SCAN_EQ = re.compile(r"\bscan=(\d+)")  # MSConvert NativeID

_BOM = b"\xef\xbb\xbf"
_INDEX_VERSION = 2  # bump when the index layout changes, so old cached indexes are rebuilt


def scan_number(scans_value: str | None, title: str | None) -> int | None:
    """SCANS= first, then a TPP title (both numbers equal), then scan=<n> in the title; else None."""
    if scans_value:
        match = _SCANS_VALUE.match(scans_value)
        if match:
            return int(match.group())
    title = title or ""
    match = _TPP_TITLE.match(title)
    if match and match.group(1) == match.group(2):
        return int(match.group(1))
    match = _TITLE_SCAN_EQ.search(title)
    return int(match.group(1)) if match else None


def index_path_for(mgf_path: str | Path) -> Path:
    digest = hashlib.sha1(os.path.realpath(mgf_path).encode("utf-8")).hexdigest()[:16]
    return paths.cache_dir() / "mgf_index" / f"{digest}.json"


def _first_float(text: str) -> float | None:
    try:
        return float(text.split()[0])
    except (IndexError, ValueError):
        return None


def _build_index(mgf_path: str | Path) -> tuple[list[list[int]], list[list]]:
    """(offsets, blocks). offsets: [[scan, byte offset of its BEGIN IONS line], ...] in file order;
    a repeated scan keeps its first block. blocks: [scan or None, PEPMASS m/z, charge, peak count]
    for every block in file order - search results number spectra by block position, not scan
    (see psm_spectra). Strict UTF-8 (a BOM is allowed): never index replacement-decoded identifiers."""
    offsets: dict[int, int] = {}
    blocks: list[list] = []
    title = scans_value = pepmass = charge = None
    peaks = 0
    block_start = position = 0
    with open(mgf_path, "rb") as f:
        for raw in f:
            line_start = position
            position += len(raw)
            if line_start == 0 and raw.startswith(_BOM):
                raw = raw[len(_BOM):]
            line = raw.decode("utf-8").strip()
            if line == "BEGIN IONS":
                title = scans_value = pepmass = charge = None
                peaks = 0
                block_start = line_start
            elif line.startswith("TITLE="):
                title = line[len("TITLE="):]
            elif line.startswith("SCANS="):
                scans_value = line[len("SCANS="):]
            elif line.startswith("PEPMASS="):
                pepmass = _first_float(line[len("PEPMASS="):])
            elif line.startswith("CHARGE="):
                match = _SCANS_VALUE.match(line[len("CHARGE="):])
                charge = int(match.group()) if match else None
            elif line[:1].isdigit():
                peaks += 1
            elif line == "END IONS":
                scan = scan_number(scans_value, title)
                if scan is not None:
                    offsets.setdefault(scan, block_start)
                blocks.append([scan, pepmass, charge, peaks])
                title = scans_value = None
    return [[scan, offset] for scan, offset in offsets.items()], blocks


def _load_index(mgf_path: str | Path) -> tuple[Path, dict]:
    """(index path, index) for `mgf_path`, rebuilt if missing or the file changed (mtime/size).
    Raises OSError / UnicodeDecodeError when the .mgf cannot be read."""
    stat = os.stat(mgf_path)
    index_path = index_path_for(mgf_path)
    try:
        saved = json.loads(index_path.read_text(encoding="utf-8"))
        if (saved.get("version") == _INDEX_VERSION and saved["mgf_mtime_ns"] == stat.st_mtime_ns
                and saved["mgf_size"] == stat.st_size):
            return index_path, saved
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    offsets, blocks = _build_index(mgf_path)
    index = {"version": _INDEX_VERSION, "mgf_mtime_ns": stat.st_mtime_ns, "mgf_size": stat.st_size,
             "offsets": offsets, "blocks": blocks}
    index_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = index_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(index), encoding="utf-8")
    os.replace(tmp, index_path)
    return index_path, index


def ensure_index(mgf_path: str | Path) -> Path:
    return _load_index(mgf_path)[0]


def scan_numbers(mgf_path: str | Path) -> list[int]:
    """Every scan number in the file, in file order, without duplicates."""
    return [scan for scan, _ in _load_index(mgf_path)[1]["offsets"]]


def blocks(mgf_path: str | Path) -> list[list]:
    """[scan or None, PEPMASS m/z, charge, peak count] for every block, in file order."""
    return _load_index(mgf_path)[1]["blocks"]


# Put in front of the model's code in the sandbox script (code_sandbox.run_code's prelude), so
# read_spectra is already defined there - in the frozen app too, where there is no .py file
# the sandbox could import. Self-contained on purpose: only the stdlib, no app imports.
_READ_SPECTRA_SOURCE = '''
def read_spectra(scans):
    """{scan: {"title", "pepmass", "charge", "rt", "mz", "intensity"}} for the requested scan
    numbers of the active .mgf file. Scans not in the file are left out (and reported)."""
    import json as _json
    import os as _os
    if isinstance(scans, (int, str)):
        scans = [scans]
    wanted = [int(s) for s in scans]
    with open(_MGF_INDEX_PATH, encoding="utf-8") as _f:
        _index = _json.load(_f)
    _stat = _os.stat(_MGF_PATH)
    if _stat.st_size != _index["mgf_size"] or _stat.st_mtime_ns != _index["mgf_mtime_ns"]:
        raise RuntimeError("the .mgf file changed after the app indexed it - ask the user to pick it again with Analyze file")
    _offsets = {scan: offset for scan, offset in _index["offsets"]}
    spectra, missing = {}, []
    with open(_MGF_PATH, "rb") as _f:
        for scan in wanted:
            if scan in spectra or scan in missing:
                continue
            if scan not in _offsets:
                missing.append(scan)
                continue
            _f.seek(_offsets[scan])
            spec = {"title": None, "pepmass": None, "charge": None, "rt": None, "mz": [], "intensity": []}
            for _raw in _f:
                line = _raw.decode("utf-8-sig").strip()
                if line == "END IONS":
                    break
                if line.startswith("TITLE="):
                    spec["title"] = line[len("TITLE="):]
                elif line.startswith("PEPMASS="):
                    spec["pepmass"] = float(line[len("PEPMASS="):].split()[0])
                elif line.startswith("CHARGE="):
                    spec["charge"] = line[len("CHARGE="):]
                elif line.startswith("RTINSECONDS="):
                    spec["rt"] = float(line[len("RTINSECONDS="):])
                elif line and line[0].isdigit():
                    mz_str, intensity_str = line.split()[:2]
                    spec["mz"].append(float(mz_str))
                    spec["intensity"].append(float(intensity_str))
            spectra[scan] = spec
    if missing:
        print(f"read_spectra: these scans are not in the file and were skipped: {missing}")
    return spectra
'''


def sandbox_prelude(mgf_path: str | Path, index_path: str | Path) -> str:
    """Source that defines read_spectra(scans) for `mgf_path`, to run before the model's code."""
    return f"_MGF_PATH = {str(mgf_path)!r}\n_MGF_INDEX_PATH = {str(index_path)!r}\n{_READ_SPECTRA_SOURCE}"
