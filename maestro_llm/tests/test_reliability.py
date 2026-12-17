"""Focused, offline regressions. From desktop_app/:

    python3 -m unittest discover -s tests -v      (or: python3 tests/test_reliability.py)

Only engine/model/storage boundaries are mocked; real widgets, handlers and Qt signals run.
The app's data/cache/log folders are redirected to a temporary folder before the app is
imported, and the Ollama host points at a closed local port, so no test touches real app
data or a real Ollama server.
"""
import atexit
import copy
import csv
import json
import os
from pathlib import Path
import shutil
import socket
import tempfile
import threading
import time
import types
import sys
import unittest
from unittest.mock import patch

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QObject, QStandardPaths, Qt, QEventLoop, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidget

TEMP_ROOT = tempfile.mkdtemp(prefix="pa_tests_")
atexit.register(shutil.rmtree, TEMP_ROOT, ignore_errors=True)

# Redirect every app folder (data, cache, logs, Documents for the default project folder)
# before main.py is imported: it computes ANALYSIS_STATE_PATH from paths.data_dir() at import
# time, and data_dir() creates the folder.
from proteomics_assistant.core import paths

_FAKE_LOCATIONS = Path(TEMP_ROOT) / "app_locations"


def _fake_location(kind: QStandardPaths.StandardLocation) -> Path:
    return _FAKE_LOCATIONS / kind.name


paths._location = _fake_location


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Importing the optional engines can initialize GPU libraries and create output_dir.
_saved_modules = {}
for name in ("specollate_runner", "proteorift_runner"):
    module = types.ModuleType("proteomics_assistant.search." + name)
    _saved_modules[module.__name__] = sys.modules.get(module.__name__)
    for symbol in ("run_specollate", "run_specollate_sample", "run_proteorift", "run_proteorift_sample",
                   "estimate_runtime_bucket", "pick_device"):
        setattr(module, symbol, lambda *a, **k: None)
    module.DEFAULT_SEARCH_PARAMS = {"precursor_tolerance": 10.0}
    sys.modules[module.__name__] = module

from proteomics_assistant.ui import main, widgets
from proteomics_assistant.llm import workers, ollama_client
from proteomics_assistant.sandbox import claim_guard, mgf_spectra, psm_spectra
from proteomics_assistant.search import percolator_runner as fdr

for name, previous in _saved_modules.items():
    if previous is None:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = previous

APP = QApplication.instance() or QApplication([])
# Any request a test forgets to stub fails fast with "connection refused" instead of reaching
# a real Ollama on 127.0.0.1:11434.
DEAD_HOST = f"http://127.0.0.1:{_closed_port()}"
ollama_client.set_host(DEAD_HOST)


class ControlledWorker(QObject):
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)
    finished = pyqtSignal()
    chunk_received = pyqtSignal(str)
    tool_ran = pyqtSignal(str, dict, str)
    status_changed = pyqtSignal(str)
    instances = []

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.args, self.kwargs = args, kwargs
        self.cancelled = self.running = False
        self.instances.append(self)

    def start(self):
        self.running = True

    def isRunning(self):
        return self.running

    def cancel(self):
        self.cancelled = True

    def done(self, result=None, error=None):
        if error:
            self.failed.emit(error)
        else:
            self.finished_ok.emit(result)
        self.finish()

    def finish(self):
        self.running = False
        self.finished.emit()
        APP.processEvents()

    def wait(self, msecs=None):
        return not self.running


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for target, value in (
            ("_load_analysis_target", (None, None)),
            ("_save_analysis_target", None),
        ):
            p = patch.object(main, target, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(main.paths, "project_dir", return_value=self.root / "export")
        p.start()
        self.addCleanup(p.stop)
        ControlledWorker.instances = []
        for symbol in ("CallableWorker", "StreamChatWorker", "ToolChatWorker"):
            p = patch.object(main, symbol, ControlledWorker)
            p.start()
            self.addCleanup(p.stop)
        self.window = main.MainWindow()
        self.window.show()
        APP.processEvents()
        self.addCleanup(self.cleanup_window)

    def cleanup_window(self):
        for worker in ControlledWorker.instances:
            if worker.running:
                worker.cancel()
                worker.finish()
        self.window.hide()
        self.window.deleteLater()
        APP.processEvents()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return path

    def labels(self, widget=None):
        return "\n".join(x.text() for x in (widget or self.window).findChildren(QLabel))

    def send(self, text="hello"):
        self.window.input_line.setText(text)
        self.window._on_send_clicked()

    def upload(self, engine="specollate", ready=True):
        w = self.window
        w.context["pending_engine"] = engine
        w.active_card = w._add_card(engine)
        if ready:
            w.active_card.mgf_path = "input.mgf"
            w.active_card.peptide_path = "input.fasta"
            w.active_card._update_run_enabled()
        return w.active_card


class DecodeTests(Fixture):
    def test_bad_mgf_clean_retry(self):
        p = self.write("bad.mgf", b"BEGIN IONS\nTITLE=bad\xff.12.12.2\nEND IONS\n")
        w = self.window
        w.context.update(analysis_dir=str(self.root), analysis_file=p.name, pending_target_note="attachment")
        w.history.append({"role": "assistant", "content": "prior"})
        before = copy.deepcopy(w.history)
        self.send("random spectrum")
        self.assertEqual(w.history, before)
        self.assertEqual(w.context["pending_target_note"], "attachment")
        self.assertFalse(w.busy)
        self.assertFalse(ControlledWorker.instances)
        self.assertIn("UTF-8", self.labels())
        self.assertEqual(p.read_bytes(), b"BEGIN IONS\nTITLE=bad\xff.12.12.2\nEND IONS\n")
        p.write_text("\ufeffBEGIN IONS\r\nTITLE=тест.24.24.2\r\nEND IONS\r\n", encoding="utf-8")
        self.send("random spectrum")
        self.assertEqual(len(w.history), 2)
        self.assertIn("24", w.history[-1]["content"])
        self.assertTrue(w.busy)

    def test_missing_mgf_stops_before_history(self):
        self.window.context.update(analysis_dir=str(self.root), analysis_file="missing.mgf")
        self.send("random spectrum")
        self.assertFalse(self.window.busy)
        self.assertEqual(self.window.history, [])
        self.assertIn("Could not", self.labels())

    def test_mgf_unicode_bom_and_cache(self):
        p = self.write("scan.mgf", "\ufeffBEGIN IONS\r\nTITLE=α.12.12.2\r\nEND IONS\r\n")
        self.assertEqual(mgf_spectra.scan_numbers(p), [12])
        p.write_bytes(b"BEGIN IONS\nSCANS=21\nEND IONS\n" + b" " * 9000 + b"\xff")
        with self.assertRaises(UnicodeDecodeError):
            mgf_spectra.scan_numbers(p)
        p.write_text("BEGIN IONS\nSCANS=99\nEND IONS\n", encoding="utf-8")
        self.assertEqual(mgf_spectra.scan_numbers(p), [99])

    def test_unreadable_mgf_is_not_selected(self):
        p = self.write("bad.mgf", b"BEGIN IONS\nTITLE=bad\xff.12.12.2\nEND IONS\n")
        with patch.object(main.QFileDialog, "getOpenFileName", return_value=(str(p), "")):
            self.window._on_pick_analysis_file()
        self.assertIsNone(self.window.context["analysis_file"])
        self.assertIn("UTF-8", self.labels())


MGF_SAMPLE = (
    "\ufeffBEGIN IONS\r\n"
    "TITLE=run_a.7848.7848.3\r\nRTINSECONDS=1923.5\r\nPEPMASS=708.01 43437924.85\r\nCHARGE=3+\r\n"
    "101.5 10\r\n202.25 20.5\r\nEND IONS\r\n"
    "BEGIN IONS\nTITLE=Spectrum controllerType=0 scan=55\nPEPMASS=400.2\nCHARGE=2+\n150.0 7\nEND IONS\n"
    "BEGIN IONS\nTITLE=anything\nSCANS=1234-1236\nPEPMASS=500.5\n300.0 9\nEND IONS\n"
    "BEGIN IONS\nTITLE=run_a.7848.7848.2\nPEPMASS=1.0\n1.0 1\nEND IONS\n"  # duplicate scan: first block wins
    "BEGIN IONS\nTITLE=no_scan_here\nPEPMASS=2.0\n2.0 2\nEND IONS\n"
)


class MgfSpectraTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.addCleanup(tmp.cleanup)
        self.mgf = Path(tmp.name) / "sample.mgf"
        self.mgf.write_text(MGF_SAMPLE, encoding="utf-8")

    def read_spectra(self, scans, mgf=None):
        """read_spectra exactly as the sandbox defines it, run here without the sandbox."""
        mgf = mgf or self.mgf
        namespace = {}
        exec(mgf_spectra.sandbox_prelude(mgf, mgf_spectra.ensure_index(mgf)), namespace)  # noqa: S102
        return namespace["read_spectra"](scans)

    def test_scan_formats_and_order(self):
        self.assertEqual(mgf_spectra.scan_numbers(self.mgf), [7848, 55, 1234])

    def test_read_spectra_fields(self):
        spectra = self.read_spectra({7848, 55, 1234})
        self.assertEqual(sorted(spectra), [55, 1234, 7848])
        spec = spectra[7848]
        self.assertEqual(spec["title"], "run_a.7848.7848.3")
        self.assertEqual((spec["pepmass"], spec["charge"], spec["rt"]), (708.01, "3+", 1923.5))
        self.assertEqual((spec["mz"], spec["intensity"]), ([101.5, 202.25], [10.0, 20.5]))
        self.assertEqual(spectra[55]["mz"], [150.0])
        self.assertIsNone(spectra[55]["rt"])
        self.assertEqual(spectra[1234]["intensity"], [9.0])

    def test_missing_and_single_scans(self):
        from contextlib import redirect_stdout
        from io import StringIO
        out = StringIO()
        with redirect_stdout(out):
            spectra = self.read_spectra([55, 999999])
        self.assertEqual(list(spectra), [55])
        self.assertIn("999999", out.getvalue())
        self.assertEqual(list(self.read_spectra(7848)), [7848])
        self.assertEqual(list(self.read_spectra("55")), [55])

    def test_changed_file_is_reindexed(self):
        self.assertEqual(mgf_spectra.scan_numbers(self.mgf), [7848, 55, 1234])
        self.mgf.write_text("BEGIN IONS\nSCANS=42\nPEPMASS=1.5\n10.0 1\nEND IONS\n", encoding="utf-8")
        self.assertEqual(mgf_spectra.scan_numbers(self.mgf), [42])
        self.assertEqual(self.read_spectra({42})[42]["pepmass"], 1.5)

    def test_file_changed_after_index_fails_clearly(self):
        prelude = mgf_spectra.sandbox_prelude(self.mgf, mgf_spectra.ensure_index(self.mgf))
        self.mgf.write_text(MGF_SAMPLE + "\n", encoding="utf-8")
        namespace = {}
        exec(prelude, namespace)  # noqa: S102
        with self.assertRaisesRegex(RuntimeError, "changed"):
            namespace["read_spectra"]({7848})

    @unittest.skipUnless(Path("/usr/bin/sandbox-exec").exists(), "needs macOS sandbox-exec")
    def test_read_spectra_inside_real_sandbox(self):
        from proteomics_assistant.sandbox import code_sandbox
        run_dir = paths.workspace_dir() / "mgf_spectra_test"
        run_dir.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, run_dir, True)
        index = mgf_spectra.ensure_index(self.mgf)
        prelude = mgf_spectra.sandbox_prelude(self.mgf, index)
        code = "s = read_spectra({7848, 1234})\nprint(sorted(s), s[7848]['mz'])"
        result = code_sandbox.run_code(code, str(run_dir), read_paths=[str(self.mgf), str(index)], prelude=prelude)
        self.assertTrue(result["ok"], result)
        self.assertIn("[1234, 7848] [101.5, 202.25]", result["stdout"])
        # Without the read permission the sandbox still blocks the file, prelude or not.
        blocked = code_sandbox.run_code(code, str(run_dir), prelude=prelude)
        self.assertFalse(blocked["ok"])
        # Code without a prelude is unaffected, and read_spectra does not exist there.
        plain = code_sandbox.run_code("print('read_spectra' in globals())", str(run_dir))
        self.assertEqual(plain["stdout"].strip(), "False")


class RecolorTests(unittest.TestCase):
    def fixed(self, code):
        from proteomics_assistant.sandbox import code_sandbox
        return code_sandbox._check_imports(code)

    def test_comparison_strings_are_not_recolored(self):
        code = 'c = "tab:blue" if t == "b" else "tab:red"\nplt.vlines([1], 0, [1], colors=c)'
        self.assertEqual(self.fixed(code), code)

    def test_white_and_black_colors_still_replaced(self):
        out = self.fixed('c = ["white" if v else "black" for v in x]\nplt.vlines(m, 0, i, colors=c)\nplt.plot(a, color="w")')
        self.assertNotIn("white", out)
        self.assertNotIn("black", out)
        self.assertIn("tab:orange", out)
        self.assertIn("tab:purple", out)


def _mgf_block(title, pepmass, charge, mzs):
    peaks = "".join(f"{mz} {100 + i}\n" for i, mz in enumerate(mzs))
    return f"BEGIN IONS\nTITLE={title}\nPEPMASS={pepmass} 999\nCHARGE={charge}+\n{peaks}END IONS\n"


# C[57.02146]GK: b1 161.0379, b2 218.0594, y1 147.1128, y2 204.1343; neutral mass 363.1576.
PSM_MGF = (
    _mgf_block("r.400.400.2", 500.0, 2, [100.0, 200.0, 300.0])  # 3 peaks: SpeCollate skips it
    + _mgf_block("r.501.501.2", 182.586076, 2, [161.04, 218.06, 147.11, 204.13] + [400.0 + i for i in range(6)])
    + _mgf_block("r.502.502.3", 300.0, 3, [500.0 + i for i in range(10)])
)
PIN_HEADER = "SpecId\tLabel\tScanNr\tSNAP\tExpMass\tCalcMass\tPeptide\tProteins\n"
PSMS_HEADER = "PSMId\tscore\tq-value\tposterior_error_prob\tpeptide\tproteinIds\trt\n"


class PsmSpectraTests(unittest.TestCase):
    def test_mgf_prompt_has_no_result_file_instructions(self):
        mgf = ollama_client.ANALYSIS_ADDENDUM_MGF
        for gone in ("percolator", "fdr_summary", "read_table", "columns.tolist", "target.pin"):
            self.assertNotIn(gone, mgf)
        for kept in ("Only pandas, numpy", "fresh process", "fabricated data", "plt.savefig", "near-white",
                     "to_csv", "print() whatever"):
            self.assertIn(kept, mgf)
        self.assertIn('pd.read_table("percolator/', ollama_client.ANALYSIS_ADDENDUM_BASE)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.addCleanup(tmp.cleanup)
        self.mgf = Path(tmp.name) / "psm.mgf"
        self.mgf.write_text(PSM_MGF, encoding="utf-8")
        self.runs = paths.engine_output_dir("specollate") / "runs"
        self.addCleanup(shutil.rmtree, self.runs, True)

    def make_run(self, name, pin_rows, psm_rows):
        run = self.runs / name
        (run / "percolator").mkdir(parents=True)
        (run / "target.pin").write_text(PIN_HEADER + "".join(pin_rows), encoding="utf-8")
        (run / "percolator" / "percolator.target.psms.txt").write_text(PSMS_HEADER + "".join(psm_rows), encoding="utf-8")
        return run

    def good_run(self, name):
        # ScanNr counts only the kept blocks: 0 is scan 501, 1 is scan 502.
        return self.make_run(name, [
            "target-1\t1\t0\t1.0\t363.16\t363.1576\tC[57.02146]GK\tP1\n",
            "target-2\t1\t1\t1.0\t896.98\t896.98\tPEPTIDEK\tP2\n",
        ], ["target-1\t2.5\t0.004\t0.001\tC[57.02146]GK\tP1\tnan\n"])

    def annotated(self, scans):
        psm_path, _ = psm_spectra.ensure_psm_file(self.mgf)
        namespace = {}
        exec(mgf_spectra.sandbox_prelude(self.mgf, mgf_spectra.ensure_index(self.mgf))  # noqa: S102
             + psm_spectra.sandbox_prelude(psm_path), namespace)
        return namespace["read_annotated_spectra"](scans)

    def test_scan_nr_counts_only_kept_blocks_and_ions_match(self):
        self.good_run("2026-01-01_10-00-00")
        spectra = self.annotated({501, 502})
        self.assertEqual(spectra[501]["peptide"], "C[57.02146]GK")
        self.assertEqual(spectra[501]["q_value"], 0.004)
        self.assertEqual(sorted(m["ion"] for m in spectra[501]["matches"]), ["b1", "b2", "y1", "y2"])
        self.assertEqual({m["mz"]: m["type"] for m in spectra[501]["matches"]}[147.11], "y")
        # Every b/y ion of the peptide, matched or not, with constant intensity 1 (charge 2: z=1 only).
        theoretical = {t["ion"]: t for t in spectra[501]["theoretical"]}
        self.assertEqual(sorted(theoretical), ["b1", "b2", "y1", "y2"])
        self.assertEqual({t["intensity"] for t in theoretical.values()}, {1})
        self.assertAlmostEqual(theoretical["y1"]["mz"], 147.1128, places=3)
        self.assertEqual(theoretical["b2"]["type"], "b")
        for m in spectra[501]["matches"]:
            self.assertEqual(theoretical[m["ion"]]["mz"], m["theoretical_mz"])
        self.assertIsNone(spectra[502]["peptide"])  # in the .pin, but not a Percolator PSM
        self.assertEqual(spectra[502]["matches"], [])
        self.assertEqual(spectra[502]["theoretical"], [])

    def test_results_of_another_mgf_are_never_used(self):
        older = self.good_run("2026-01-01_10-00-00")
        # Newest run, but its masses belong to a different .mgf: skipped for the older matching one.
        self.make_run("2026-02-01_10-00-00", ["target-9\t1\t0\t1523.72\t1523.72\tNLMLSTSEEMIEK\tP9\n"],
                      ["target-9\t2\t0.001\t0.001\tNLMLSTSEEMIEK\tP9\tnan\n"])
        self.assertEqual(psm_spectra.find_matching_run(self.mgf), older)
        shutil.rmtree(older)
        self.assertIsNone(psm_spectra.find_matching_run(self.mgf))
        self.assertIsNone(psm_spectra.ensure_psm_file(self.mgf))

    def test_mass_mismatch_row_is_dropped(self):
        run = self.good_run("2026-01-01_10-00-00")
        with open(run / "target.pin", "a", encoding="utf-8") as f:
            f.write("target-3\t1\t1\t1.0\t1000.00\t1000.0\tWRONGK\tP3\n")
        with open(run / "percolator" / "percolator.target.psms.txt", "a", encoding="utf-8") as f:
            f.write("target-3\t1\t0.01\t0.01\tWRONGK\tP3\tnan\n")
        # 1 of 3 rows wrong is below the 95% bar: the whole run is not trusted for this .mgf.
        self.assertIsNone(psm_spectra.find_matching_run(self.mgf))
        table, mismatched = psm_spectra._build_table(self.mgf, run)
        self.assertEqual(mismatched, 1)
        self.assertEqual(sorted(table), [501])

    def test_tolerance_picks_nearest_peak_and_rejects_ppm(self):
        # y1 is 147.1128: 147.113 is 0.0002 off, 147.06 is 0.053 off but more intense (101 vs 100).
        scan_501 = _mgf_block("r.501.501.2", 182.586076, 2,
                              [147.1130, 147.06, 161.04, 218.06, 204.13] + [400.0 + i for i in range(5)])
        mgf = PSM_MGF.replace(_mgf_block("r.501.501.2", 182.586076, 2,
                                         [161.04, 218.06, 147.11, 204.13] + [400.0 + i for i in range(6)]), scan_501)
        self.assertNotEqual(mgf, PSM_MGF)
        self.mgf.write_text(mgf, encoding="utf-8")
        self.good_run("2026-01-01_10-00-00")
        with patch("builtins.print"):
            narrow = self.annotated({501})[501]
            psm_path, _ = psm_spectra.ensure_psm_file(self.mgf)
            namespace = {}
            exec(mgf_spectra.sandbox_prelude(self.mgf, mgf_spectra.ensure_index(self.mgf))  # noqa: S102
                 + psm_spectra.sandbox_prelude(psm_path), namespace)
            wide = namespace["read_annotated_spectra"]({501}, tolerance=0.1)[501]
            # Peaks off by: y1 1.4 ppm, b2 2.8 ppm, b1 13 ppm, y2 21 ppm.
            ppm_5 = namespace["read_annotated_spectra"]({501}, tolerance_ppm=5)[501]
            ppm_15 = namespace["read_annotated_spectra"]({501}, tolerance_ppm=15)[501]
        y1 = {m["ion"]: m for m in narrow["matches"]}["y1"]
        self.assertEqual(narrow["tolerance"], "0.02 Da")
        self.assertEqual(y1["mz"], 147.113)
        self.assertAlmostEqual(y1["theoretical_mz"], 147.1128, places=3)
        self.assertLess(abs(y1["error"]), 0.001)
        # The wider window also holds 147.06 (more intense): the nearest peak is still chosen.
        self.assertEqual({m["ion"]: m["mz"] for m in wide["matches"]}["y1"], 147.113)
        self.assertEqual(ppm_5["tolerance"], "5 ppm")
        self.assertEqual(sorted(m["ion"] for m in ppm_5["matches"]), ["b2", "y1"])
        self.assertEqual(sorted(m["ion"] for m in ppm_15["matches"]), ["b1", "b2", "y1"])
        # 20: ppm passed as Da; 2e-05: 20 ppm wrongly converted to Da (seen from the real model).
        for bad in (20, 2e-05, 0, -0.02, "0.02", True):
            with self.assertRaisesRegex(ValueError, "tolerance"):
                namespace["read_annotated_spectra"]({501}, tolerance=bad)
        for bad in (0, -5, 500, "20"):
            with self.assertRaisesRegex(ValueError, "tolerance_ppm"):
                namespace["read_annotated_spectra"]({501}, tolerance_ppm=bad)
        with self.assertRaisesRegex(ValueError, "not both"):
            namespace["read_annotated_spectra"]({501}, tolerance=0.02, tolerance_ppm=20)

    def test_list_identified_scans_and_unreliable_warning(self):
        self.make_run("2026-01-01_10-00-00", [
            "target-1\t1\t0\t1.0\t363.16\t363.1576\tC[57.02146]GK\tP1\n",
            "target-2\t1\t1\t1.0\t896.98\t896.98\tPEPTIDEK\tP2\n",
        ], ["target-1\t2.5\t0.05\t0.001\tC[57.02146]GK\tP1\tnan\n"])
        psm_path, _ = psm_spectra.ensure_psm_file(self.mgf)
        namespace = {}
        exec(mgf_spectra.sandbox_prelude(self.mgf, mgf_spectra.ensure_index(self.mgf))  # noqa: S102
             + psm_spectra.sandbox_prelude(psm_path), namespace)
        with patch("builtins.print") as printed:
            self.assertEqual(namespace["list_identified_scans"](max_q=0.01), [])
            self.assertIn("lowest q-value in these results is 0.05", str(printed.call_args))
            self.assertEqual(namespace["list_identified_scans"](max_q=0.10, limit=5),
                             [{"scan": 501, "peptide": "C[57.02146]GK", "q_value": 0.05}])
            namespace["read_annotated_spectra"]({501})
            self.assertIn("identification unreliable", str(printed.call_args_list))
        for bad in ({"max_q": 0}, {"max_q": 2}, {"limit": 21}, {"limit": 0}, {"limit": 2.5}):
            with self.assertRaises(ValueError):
                namespace["list_identified_scans"](**bad)

    def test_unsupported_peptide_notation_fails_clearly(self):
        self.make_run("2026-01-01_10-00-00", ["target-1\t1\t0\t1.0\t363.16\t363.1576\tC(57)GK\tP1\n"],
                      ["target-1\t2.5\t0.004\t0.001\tC(57)GK\tP1\tnan\n"])
        with self.assertRaisesRegex(ValueError, "unsupported peptide notation"):
            self.annotated({501})

    @unittest.skipUnless(Path("/usr/bin/sandbox-exec").exists(), "needs macOS sandbox-exec")
    def test_read_annotated_spectra_inside_real_sandbox(self):
        from proteomics_assistant.sandbox import code_sandbox
        self.good_run("2026-01-01_10-00-00")
        run_dir = paths.workspace_dir() / "psm_spectra_test"
        run_dir.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, run_dir, True)
        index = mgf_spectra.ensure_index(self.mgf)
        psm_path, _ = psm_spectra.ensure_psm_file(self.mgf)
        prelude = mgf_spectra.sandbox_prelude(self.mgf, index) + psm_spectra.sandbox_prelude(psm_path)
        code = "s = read_annotated_spectra({501})\nprint(s[501]['peptide'], len(s[501]['matches']))"
        result = code_sandbox.run_code(code, str(run_dir), read_paths=[str(self.mgf), str(index), str(psm_path)],
                                       prelude=prelude)
        self.assertTrue(result["ok"], result)
        self.assertIn("C[57.02146]GK 4", result["stdout"])


class PreviewTests(Fixture):
    def card(self, names):
        return widgets.AnalysisCard("print('test')", {"ok": True, "files_written": names}, str(self.root))

    def test_failures_do_not_hide_image(self):
        pix = QPixmap(4, 4)
        pix.fill()
        pix.save(str(self.root / "plot.png"))
        for name, content in (("bad.csv", b"a\n\xff"), ("large.csv", "a\n" + "x" * 131073),
                              ("missing.csv", None)):
            with self.subTest(name=name):
                if content is not None:
                    self.write(name, content)
                card = self.card([name, "plot.png"])
                self.assertIn("Preview unavailable", self.labels(card))
                self.assertEqual(len(card.findChildren(widgets.ClickableImage)), 1)
                self.assertTrue(any(b.text() == "Open file" for b in card.findChildren(QPushButton)))
                if content is not None:
                    self.assertEqual((self.root / name).read_bytes(), content if isinstance(content, bytes) else content.encode())

    def test_csv_normal_empty_multiline_and_limits(self):
        for content, rows in (("", 0), ("a,b\n", 0), ('\ufeffa,b\r\n"α\nβ",2\r\nx\r\n', 2),
                              ("a\n" + "1\n" * 50, 50), ("a\n" + "1\n" * 51, 50)):
            with self.subTest(rows=rows, size=len(content)):
                self.write("table.csv", content)
                card = self.card(["table.csv"])
                tables = card.findChildren(QTableWidget)
                if content:
                    self.assertEqual(tables[0].rowCount(), rows)
                    self.assertEqual(tables[0].horizontalHeaderItem(0).text(), "a")
                if content.count("1\n") == 51:
                    self.assertIn("first 50", self.labels(card))
                    self.assertNotIn("of 51", self.labels(card))
                self.assertFalse(any(b.text() == "Copy table" for b in card.findChildren(QPushButton)))

    def test_does_not_parse_after_lookahead(self):
        self.write("table.csv", "a\n" + "1\n" * 51 + "x" * 131073)
        card = self.card(["table.csv"])
        self.assertEqual(card.findChildren(QTableWidget)[0].rowCount(), 50)
        self.assertNotIn("Preview unavailable", self.labels(card))

    def test_wide_and_ragged_files(self):
        for content in (",".join(["x"] * 257), "a\n1,2\n", 'a\n"' + "x" * (2 * 1024 * 1024)):
            self.write("table.csv", content)
            card = self.card(["table.csv"])
            self.assertIn("Preview unavailable", self.labels(card))
            self.assertFalse(card.findChildren(QTableWidget))

    def test_failed_preview_next_csv_and_export_unchanged(self):
        bad = self.write("bad.csv", b"a\n\xff")
        good = self.write("good.csv", "a\n1\n")
        card = self.card(["bad.csv", "good.csv"])
        self.assertEqual(len(card.findChildren(QTableWidget)), 1)
        row = card.findChildren(widgets.SaveToProjectRow)[0]
        def export(source, relative):
            import shutil
            dest = self.root / "export" / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
            return dest
        with patch.object(widgets.paths, "export_to_project", side_effect=export):
            row._save()
        self.assertEqual((row._dest / "bad.csv").read_bytes(), bad.read_bytes())
        self.assertEqual((row._dest / "good.csv").read_bytes(), good.read_bytes())
        preview = next(b for b in card.findChildren(QPushButton) if b.text() == "Copy preview")
        previous = QApplication.clipboard().text()
        try:
            preview.click()
            self.assertEqual(QApplication.clipboard().text(), "a\n1")
        finally:
            QApplication.clipboard().setText(previous)


def make_run_dir(test, *names):
    """A temporary analysis folder holding real (empty) files `names`."""
    tmp = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
    test.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("a\n1\n", encoding="utf-8")
    return root


class GuardTests(unittest.TestCase):
    def test_references_and_creation(self):
        # Strict allowlist: a referenced file must really exist (or be selected / written this
        # turn), so the referenced files are real fixtures here; missing.csv stays missing.
        root = make_run_dir(self, "results.csv", "previous/plot.png", "input.csv", "offer.csv")
        known = claim_guard.KnownFiles(work_dir=str(root), analysis_file=str(root / "results.csv"))
        for text in ("I read your file results.csv", "Earlier chart: previous/plot.png",
                     "I did not save missing.csv", "Would you like me to save offer.csv?",
                     "I saved output.csv and read input.csv"):
            with self.subTest(text=text):
                self.assertEqual(claim_guard.find_violations(text, {"output.csv"}, known), [])
        for text in ("I saved missing.csv", "the saved files are: missing.csv",
                     "I read input.csv and saved missing.csv", "I saved input.csv",
                     "missing.csv was saved", "The saved files are:\n- missing.csv"):
            with self.subTest(text=text):
                self.assertTrue(claim_guard.find_violations(text, set()))
                self.assertTrue(claim_guard.find_violations(text, set(), known))
        self.assertEqual(claim_guard.find_violations("I saved output.csv", {"output.csv"}), [])
        self.assertTrue(claim_guard.find_violations("I saved other/output.csv", {"real/output.csv"}))
        self.assertTrue(claim_guard.find_violations("![plot](plot.png)", {"plot.png"}))
        self.assertTrue(claim_guard.find_violations("| a | b |\n| - | - |", set()))

    def test_path_policy(self):
        for name in ("dir/α.csv", "dir/Report.CSV", "dir/a-b.csv", "dir/a b.csv"):
            self.assertEqual(claim_guard.find_violations(f'I saved "{name}"', {name}), [])
            self.assertTrue(claim_guard.find_violations(f'I saved "{name}"', {"other/" + Path(name).name}))
        self.assertTrue(claim_guard.find_violations("I saved Report.csv", {"report.csv"}))
        self.assertTrue(claim_guard.find_violations("I saved a.csv", {"one/a.csv", "two/a.csv"}))
        self.assertTrue(claim_guard.find_violations("I read input.csv, but I saved missing.csv", set()))


class ToolTests(unittest.TestCase):
    def setUp(self):
        # The files these replies mention really exist in the run folder (strict allowlist).
        self.run_dir = str(make_run_dir(self, "input.csv", "results.csv"))

    def run_worker(self, replies, final="Done", tool_result=None, messages=None):
        source = messages or [{"role": "system", "content": "real system"}, {"role": "user", "content": "analyze"}]
        original = copy.deepcopy(source)
        worker = workers.ToolChatWorker(source, self.run_dir)
        emitted, failed, requests = [], [], []
        worker.finished_ok.connect(lambda text, additions: emitted.append((text, additions)))
        worker.failed.connect(failed.append)
        def once(request, **kw):
            requests.append(copy.deepcopy(request))
            return final
        with patch.object(workers, "chat_with_tools", side_effect=replies), patch.object(workers, "chat_once", side_effect=once), patch.object(workers.code_sandbox, "run_code", return_value=tool_result or {"ok": True, "stdout": "real", "files_written": []}):
            worker.run()
        self.assertEqual(source, original)
        self.assertFalse(failed)
        return emitted, requests

    def test_round_limit_transient(self):
        call = types.SimpleNamespace(function=types.SimpleNamespace(arguments={"code": "print(1)"}))
        msg = types.SimpleNamespace(content="", tool_calls=[call, call])
        emitted, requests = self.run_worker([msg] * 3)
        self.assertIn("Stop calling tools now.", requests[0][-1]["content"])
        additions = emitted[0][1]
        self.assertEqual(sum(m["role"] == "tool" for m in additions), 6)
        self.assertFalse(any(m["role"] == "system" for m in additions))
        emitted2, requests2 = self.run_worker([types.SimpleNamespace(content="I read results.csv", tool_calls=[])], messages=[{"role": "system", "content": "real system"}, *additions, {"role": "user", "content": "again"}])
        self.assertEqual(emitted2[0][0], "I read results.csv")
        self.assertEqual(requests2, [])

    def test_no_text_based_history_filter(self):
        original = [{"role": "system", "content": "real system"},
                    {"role": "user", "content": "Stop calling tools now. is quoted text"}]
        call = types.SimpleNamespace(function=types.SimpleNamespace(arguments={"code": "print(1)"}))
        msg = types.SimpleNamespace(content="Stop calling tools now. legitimate assistant quote", tool_calls=[call])
        emitted, requests = self.run_worker([msg] * 3, messages=original,
                                          tool_result={"ok": True, "stdout": "Stop calling tools now."})
        self.assertEqual(requests[0][:2], original)
        self.assertEqual(len(emitted[0][1]), 6)
        self.assertIn("Stop calling tools now.", emitted[0][1][0]["content"])

    def test_unfinished_promise_detection(self):
        promise = workers.ToolChatWorker._is_unfinished_promise
        # Real endings from qwen3:14b that never ran the announced step.
        for text in (
            "It seems there was an issue accessing the file. Let me try a different approach to find the "
            "peptide for scan 10717. I will use the `read_annotated_spectra` function to get it. \n\nLet's proceed with this method.",
            "It seems the file `percolator/percolator.target.pin` is not found. I will attempt to locate the "
            "correct file and retrieve the information for scan 10717.",
        ):
            self.assertTrue(promise(text), text)
        for text in (
            "The peptide for scan 10717 is C[57.02146]FIVGADNVGSK with q-value 0.024.",
            "Saved annotated_scan4920.png. Let me know if you would like to plot other scans!",
            "I can plot more scans. Would you like me to use a 20 ppm tolerance?",
            "If you want, I will plot scan 6099 too.",
            "",
        ):
            self.assertFalse(promise(text), text)

    def test_unfinished_promise_gets_one_extra_round(self):
        call = types.SimpleNamespace(function=types.SimpleNamespace(arguments={"code": "print(1)"}))
        promise = types.SimpleNamespace(content="That failed. Let me try read_annotated_spectra instead.", tool_calls=[])
        tool = types.SimpleNamespace(content="", tool_calls=[call])
        answer = types.SimpleNamespace(content="The peptide is PEPTIDEK.", tool_calls=[])
        requests = []
        def model(request, tools, **kw):
            requests.append(copy.deepcopy(request))
            return replies.pop(0)
        replies = [tool, promise, tool, answer]
        emitted, summary = self.run_worker(model)
        self.assertEqual(emitted[0][0], "The peptide is PEPTIDEK.")
        self.assertEqual(summary, [])
        self.assertEqual(len(requests), 4)
        self.assertIn("did not do it", requests[2][-1]["content"])
        # The nudge is not kept in history.
        self.assertFalse(any("did not do it" in (m.get("content") or "") for m in emitted[0][1]))
        self.assertNotIn("did not do it", requests[3][-1]["content"])
        # Promise on the last normal round: the extra round runs the tool, then the usual
        # tools-off summary of the real results ends the turn.
        requests.clear()
        replies = [tool, tool, promise, tool]
        emitted, summary = self.run_worker(model, final="Summary of real results")
        self.assertEqual(emitted[0][0], "Summary of real results")
        self.assertEqual(len(requests), 4)
        self.assertEqual(sum(m["role"] == "tool" for m in emitted[0][1]), 3)
        # A second promise in the same turn is not nudged again: it is the final answer.
        replies = [promise, promise]
        emitted, _ = self.run_worker(model)
        self.assertEqual(emitted[0][0], promise.content)
        self.assertEqual(replies, [])

    def test_correction_is_bounded(self):
        for final, expected in (("I read input.csv", "I read input.csv"), ("I saved missing.csv", "Files actually saved")):
            emitted, requests = self.run_worker([types.SimpleNamespace(content="I saved missing.csv", tool_calls=[])], final=final)
            self.assertEqual(len(requests), 1)
            self.assertTrue(emitted[0][0].startswith(expected))
            self.assertEqual(emitted[0][1], [])

    def test_failure_and_cancellation_contract(self):
        call = types.SimpleNamespace(function=types.SimpleNamespace(arguments={"code": "bad"}))
        msg = types.SimpleNamespace(content="", tool_calls=[call])
        for cancel in (False, True):
            worker = workers.ToolChatWorker([{"role": "user", "content": "analyze"}], self.run_dir)
            emitted, errors = [], []
            worker.finished_ok.connect(lambda *args: emitted.append(args))
            worker.failed.connect(errors.append)
            def summary(*args, **kwargs):
                if cancel:
                    worker.cancel()
                    return "Cancelled"
                raise RuntimeError("summary failure")
            with patch.object(workers, "chat_with_tools", return_value=msg), patch.object(workers.code_sandbox, "run_code", return_value={"ok": False, "error": "real failure"}), patch.object(workers, "chat_once", side_effect=summary):
                worker.run()
            self.assertFalse(emitted)
            self.assertEqual(errors, [] if cancel else ["summary failure"])

    def test_cancel_during_correction(self):
        worker = workers.ToolChatWorker([], self.run_dir)
        emitted = []
        worker.finished_ok.connect(lambda *args: emitted.append(args))
        def correction(*args, **kwargs):
            worker.cancel()
            return "I read input.csv"
        with patch.object(workers, "chat_once", side_effect=correction) as request:
            worker._finalize("I saved missing.csv", [], set(), 0)
        self.assertEqual(request.call_count, 1)
        self.assertFalse(emitted)

    def test_real_qthread_offline(self):
        worker = workers.ToolChatWorker([{"role": "user", "content": "read input.csv"}], self.run_dir)
        emitted = []
        loop = QEventLoop()
        worker.finished_ok.connect(lambda *args: emitted.append(args))
        worker.finished.connect(loop.quit)
        with patch.object(workers, "chat_with_tools", return_value=types.SimpleNamespace(content="I read input.csv", tool_calls=[])):
            worker.start()
            loop.exec()
            self.assertTrue(worker.wait(5000))
        APP.processEvents()
        self.assertEqual(emitted, [("I read input.csv", [])])


class OperationTests(Fixture):
    def assert_actions_blocked(self):
        w = self.window
        before = (copy.deepcopy(w.history), copy.deepcopy(w.context), w._streaming_bubble,
                  w._pending_results, w._owned_worker, len(ControlledWorker.instances))
        with patch.object(main.QFileDialog, "getExistingDirectory") as folder, patch.object(main.QFileDialog, "getOpenFileName") as file:
            w._on_pick_analysis_folder()
            w._on_pick_analysis_file()
            folder.assert_not_called()
            file.assert_not_called()
        w.restore_run(types.SimpleNamespace(run_dir=self.root))
        w._set_analysis_target("unwanted", "unwanted.csv")
        w._on_run_requested("other.mgf", "other.fasta")
        w._on_sample_requested()
        self.send("blocked")
        self.assertEqual(before, (w.history, w.context, w._streaming_bubble, w._pending_results,
                                 w._owned_worker, len(ControlledWorker.instances)))
        self.assertFalse(w.results_button.isEnabled())
        self.assertTrue(w.project_button.isEnabled())

    def test_upload_chat_mutual_exclusion(self):
        card = self.upload()
        self.send()
        router = ControlledWorker.instances[-1]
        self.assertFalse(card.run_button.isEnabled())
        self.assertFalse(card.sample_btn.isEnabled())
        card._on_run_clicked()
        card._on_sample_clicked()
        self.window._on_run_requested("a.mgf", "b.fasta")
        self.window._on_sample_requested()
        self.assertEqual(len(ControlledWorker.instances), 1)
        router.done("chat")
        chat = ControlledWorker.instances[-1]
        chat.done("answer")
        self.assertFalse(self.window.busy)
        self.assertTrue(card.run_button.isEnabled())
        card.run_button.click()
        estimate = ControlledWorker.instances[-1]
        self.window._on_sample_requested()
        self.send("blocked")
        self.assertIs(ControlledWorker.instances[-1], estimate)
        estimate.done("small")
        search = ControlledWorker.instances[-1]
        self.window._on_run_requested("other.mgf", "other.fasta")
        self.assertIs(ControlledWorker.instances[-1], search)
        search.done(error="search failed")
        self.assertFalse(self.window.busy)

    def test_busy_actions_and_modal_recheck(self):
        self.send()
        before = copy.deepcopy(self.window.context), copy.deepcopy(self.window.history)
        run = types.SimpleNamespace(run_dir=self.root)
        with patch.object(main.QFileDialog, "getExistingDirectory", return_value=str(self.root)) as picker:
            self.window._on_pick_analysis_folder()
            picker.assert_not_called()
        with patch.object(main.QFileDialog, "getOpenFileName", return_value=(str(self.root / "a.csv"), "")) as picker:
            self.window._on_pick_analysis_file()
            picker.assert_not_called()
        self.window.restore_run(run)
        self.window._set_analysis_target(str(self.root), "bad.csv")
        self.assertEqual((self.window.context, self.window.history), before)
        self.assertFalse(self.window.results_button.isEnabled())

    def test_cancel_waits_and_stale_signals(self):
        self.send()
        old = ControlledWorker.instances[-1]
        self.window._on_cancel_clicked()
        self.assertTrue(self.window.busy)
        self.send("too early")
        self.assertEqual(len(ControlledWorker.instances), 1)
        old.finish()
        self.assertFalse(self.window.busy)
        self.send("new")
        history = copy.deepcopy(self.window.history)
        old.finished_ok.emit("specollate")
        old.failed.emit("old")
        old.chunk_received.emit("stale")
        APP.processEvents()
        self.assertTrue(self.window.busy)
        self.assertEqual(self.window.history, history)
        self.assertIsNone(self.window.active_card)

    def test_search_explanation_failure_keeps_results(self):
        card = self.upload("proteorift")
        card.sample_btn.click()
        search = ControlledWorker.instances[-1]
        result = {"success": True, "device": "mps", "output_dir": str(self.root), "generated_files": ["fdr_summary.json"], "fdr_analysis": {"available": True, "confident_target_ids": 3, "unique_peptides": 2, "reported_at_q_value": .01}}
        logged = []
        self.window.app_log = logged.append
        search.done(result)
        self.assertEqual(len(logged), 1)
        self.assertIn("proteorift search finished: success=True device=mps", logged[0])
        explain = ControlledWorker.instances[-1]
        self.assertIn("ProteoRift", explain.args[0][0]["content"])
        explain.done(error="explanation failed")
        self.assertFalse(self.window.busy)
        self.assertTrue(self.window.findChildren(widgets.ResultsFolderCard))
        self.assertIsNone(self.window._pending_results)

    def test_all_phases_and_idle_recovery(self):
        w = self.window
        card = self.upload("proteorift")
        self.send()
        self.assert_actions_blocked()  # routing
        ControlledWorker.instances[-1].done("chat")
        self.assert_actions_blocked()  # ordinary chat
        ControlledWorker.instances[-1].done(error="chat failure")
        self.assertTrue(card.run_button.isEnabled())
        card.run_button.click()
        estimate = ControlledWorker.instances[-1]
        self.assert_actions_blocked()
        estimate.done(error="estimate failed; preserve unknown-size fallback")
        search = ControlledWorker.instances[-1]
        self.assert_actions_blocked()
        result = {"success": True, "output_dir": str(self.root), "generated_files": ["data.csv"]}
        search.done(result)
        explain = ControlledWorker.instances[-1]
        self.assert_actions_blocked()
        # Non-cancelled signals from completed workers, delivered after ownership transfer.
        estimate.finished_ok.emit("late estimate")
        search.failed.emit("late search error")
        self.assertIs(w._owned_worker, explain)
        self.assertTrue(w.busy)
        explain.chunk_received.emit("real ")
        explain.done("real explanation")
        self.assertFalse(w.busy)
        self.assertTrue(any(b.text() == "real explanation" for b in w.findChildren(widgets.ChatBubble)))
        self.assertTrue(w.results_button.isEnabled())
        self.assertFalse(card.run_button.isEnabled())
        # Idle restore, including an older summary, routes to real tool-chat handlers.
        self.write("fdr_summary.json", json.dumps({"available": True, "confident_target_ids": 3,
                                                   "unique_peptides": 2, "reported_at_q_value": .01}))
        from datetime import datetime
        run = types.SimpleNamespace(run_dir=self.root, engine="proteorift", timestamp=datetime(2020, 1, 1))
        with patch.object(main.code_sandbox, "working_dir_for", return_value=(str(self.root), [])):
            w.restore_run(run)
        self.assertEqual(w._phase, "analyzing")
        self.assert_actions_blocked()
        tool = ControlledWorker.instances[-1]
        self.assertIn('"confident_target_ids": 3', tool.args[0][-1]["content"])
        self.assertIn("passing target PSMs", tool.args[0][0]["content"])
        tool.done("Restored summary")
        self.assertFalse(w.busy)

    def test_modal_picker_reentrancy_and_idle_selection(self):
        w = self.window
        def folder(*args):
            self.send("started while dialog open")
            return str(self.root)
        with patch.object(main.QFileDialog, "getExistingDirectory", side_effect=folder):
            w._on_pick_analysis_folder()
        self.assertIsNone(w.context["analysis_dir"])
        ControlledWorker.instances[-1].done(error="routing failed")
        with patch.object(main.QFileDialog, "getExistingDirectory", return_value=""):
            before = copy.deepcopy(w.context)
            w._on_pick_analysis_folder()
            self.assertEqual(w.context, before)
        w.input_line.clear()
        with patch.object(main.QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            w._on_pick_analysis_folder()
        self.assertEqual(w.context["analysis_dir"], str(self.root))
        p = self.write("picked.csv", "a\n1\n")
        with patch.object(main.QFileDialog, "getOpenFileName", return_value=(str(p), "")):
            w._on_pick_analysis_file()
        self.assertEqual(w.context["analysis_file"], p.name)

    def test_restore_dialog_busy_recheck_and_missing_run(self):
        from proteomics_assistant.ui import restore_dialog
        from datetime import datetime
        w = self.window
        run = types.SimpleNamespace(run_dir=self.root, engine="specollate", timestamp=datetime(2020, 1, 1))
        def modal():
            self.send("reentrant")
            return restore_dialog.QDialog.DialogCode.Accepted
        dialog = types.SimpleNamespace(exec=modal, selected_run=run)
        with patch.object(restore_dialog.run_history, "list_recent_runs", return_value=[run]), patch.object(restore_dialog, "RestoreResultsDialog", return_value=dialog):
            restore_dialog.offer_restore(w)
        self.assertIsNone(w.context["analysis_dir"])
        ControlledWorker.instances[-1].done(error="done")
        before = copy.deepcopy(w.context), copy.deepcopy(w.history)
        w.restore_run(types.SimpleNamespace(run_dir=self.root / "missing"))
        self.assertEqual((w.context, w.history), before)

    def test_queued_stale_signals_and_card_engine_switch(self):
        old_card = self.upload("specollate")
        self.send("use proteorift")
        router = ControlledWorker.instances[-1]
        router.done("proteorift")
        self.assertFalse(old_card.isEnabled())
        new_card = self.window.active_card
        self.assertIsNot(new_card, old_card)
        self.assertFalse(new_card.run_button.isEnabled())
        self.assertTrue(new_card.sample_btn.isEnabled())
        old_card.sample_requested.emit(None)
        self.assertEqual(len(ControlledWorker.instances), 1)
        new_card.sample_btn.click()
        search = ControlledWorker.instances[-1]
        self.assertEqual(self.window.context["running_engine"], "proteorift")
        router.finished_ok.connect(self.window._on_router_result, Qt.ConnectionType.QueuedConnection)
        # The public callback's cancellation check is supplemented by connection ownership
        # for production wiring; test that production queued delivery is fenced too.
        router.cancel()
        router.finished_ok.emit("specollate")
        APP.processEvents()
        self.assertIs(self.window._owned_worker, search)
        search.done(error="done")

    def test_stop_tool_waits_before_target_change(self):
        w = self.window
        w.context["analysis_dir"] = str(self.root)
        with patch.object(main.code_sandbox, "working_dir_for", return_value=(str(self.root), [])):
            self.send("analyze")
            ControlledWorker.instances[-1].done("chat")
        tool = ControlledWorker.instances[-1]
        w._on_cancel_clicked()
        self.assert_actions_blocked()
        tool.tool_ran.emit("stale", {"ok": True}, str(self.root))
        tool.status_changed.emit("stale status")
        self.assertFalse(w.findChildren(widgets.AnalysisCard))
        tool.finish()
        w._set_analysis_target(None, None)
        self.assertIsNone(w.context["analysis_dir"])

    def test_real_qthreads_and_gui_signal_delivery(self):
        w = self.window
        loop = QEventLoop()
        original_finish = w._worker_finished
        def finished(worker):
            original_finish(worker)
            if not w.busy:
                loop.quit()
        with patch.object(main, "CallableWorker", workers.CallableWorker), patch.object(main, "StreamChatWorker", workers.StreamChatWorker), patch.object(main, "classify_search_intent", return_value="chat"), patch.object(workers, "stream_chat", return_value=iter(["real ", "reply"])), patch.object(w, "_worker_finished", side_effect=finished):
            self.send("hello")
            loop.exec()
            self.assertTrue(w._router_thread.wait(5000))
            self.assertTrue(w._chat_thread.wait(5000))
        APP.processEvents()
        self.assertFalse(w.busy)
        self.assertEqual(w.history[-1], {"role": "assistant", "content": "real reply"})
        self.assertTrue(any(b.text() == "real reply" for b in w.findChildren(widgets.ChatBubble)))
        self.assertEqual(w._live_workers, [])

    def test_repeat_orders_and_invalid_card_recovery(self):
        w = self.window
        card = self.upload(ready=False)
        card.tolerance_spin.setValue(8.5)
        for mode in ("success", "failure", "cancel") * 3:
            self.send("question")
            router = ControlledWorker.instances[-1]
            if mode == "cancel":
                w._on_cancel_clicked()
                router.finish()
            elif mode == "failure":
                router.done(error="router failure")
            else:
                router.done("chat")
                chat = ControlledWorker.instances[-1]
                chat.done("answer")
            self.assertFalse(w.busy)
            self.assertFalse(card.run_button.isEnabled())
            self.assertTrue(card.sample_btn.isEnabled())
            self.assertEqual(card.tolerance_spin.value(), 8.5)

    def test_sample_run_passes_the_selected_mods(self):
        card = self.upload("proteorift", ready=False)
        card.mod_checks["acetyl"].setChecked(True)
        card.mod_checks["phospho"].setChecked(True)
        card.sample_btn.click()
        search = ControlledWorker.instances[-1]
        self.assertIs(search.args[2], main.run_proteorift_sample)
        self.assertEqual(search.args[3]["mods"], ["acetyl", "phospho"])
        self.assertEqual(search.args[3]["precursor_tolerance"], card.tolerance_spin.value())
        self.assertFalse(any(check.isEnabled() for check in card.mod_checks.values()))
        search.done(error="search failed")


class ModChoiceTests(unittest.TestCase):
    def card(self, **options):
        card = widgets.UploadCard(show_params=True, **options)
        self.addCleanup(card.deleteLater)
        return card

    def test_proteorift_card_mod_choice(self):
        card = self.card(show_charge=False, show_mods=True)
        self.assertEqual(card.search_params()["mods"], [])
        card.mod_checks["phospho"].setChecked(True)
        self.assertEqual(card.search_params()["mods"], ["phospho"])
        for check in card.mod_checks.values():
            check.setChecked(True)
        self.assertEqual(card.search_params()["mods"], ["oxidation", "acetyl", "phospho"])
        card._set_running(True)
        self.assertFalse(any(check.isEnabled() for check in card.mod_checks.values()))
        card._set_running(False)
        self.assertTrue(all(check.isEnabled() for check in card.mod_checks.values()))

    def test_fixed_carbamidomethyl_is_shown_checked_and_locked(self):
        card = self.card(show_charge=False, show_mods=True)
        fixed = [c for c in card.findChildren(widgets.QCheckBox) if c.text() == card.FIXED_MOD_LABEL]
        self.assertEqual(len(fixed), 1)
        self.assertTrue(fixed[0].isChecked())
        self.assertFalse(fixed[0].isEnabled())
        card._set_running(True)
        card._set_running(False)
        self.assertFalse(fixed[0].isEnabled())
        self.assertNotIn("carbamidomethyl", card.search_params()["mods"])

    def test_mod_notes_follow_the_checked_count(self):
        card = self.card(show_charge=False, show_mods=True)
        # isHidden: the card itself is never shown, so isVisible() would be False for everything.
        self.assertTrue(card.sample_mods_note.isHidden())
        self.assertTrue(card.several_mods_warning.isHidden())
        card.mod_checks["oxidation"].setChecked(True)
        self.assertFalse(card.sample_mods_note.isHidden())
        self.assertTrue(card.several_mods_warning.isHidden())
        card.mod_checks["phospho"].setChecked(True)
        self.assertFalse(card.several_mods_warning.isHidden())
        card.mod_checks["oxidation"].setChecked(False)
        card.mod_checks["phospho"].setChecked(False)
        self.assertTrue(card.sample_mods_note.isHidden())
        self.assertTrue(card.several_mods_warning.isHidden())

    def test_specollate_card_has_no_mod_choice(self):
        card = self.card()
        self.assertNotIn("mods", card.search_params())
        self.assertEqual(card.findChildren(widgets.QCheckBox), [])
        self.assertTrue(card.sample_mods_note.isHidden())

    def test_card_keys_are_the_runner_names(self):
        # proteorift_runner was stubbed while ui.main was imported; this imports the real one.
        had_output_dir = Path("output_dir").exists()
        try:
            from proteomics_assistant.search import proteorift_runner
        except Exception as exc:  # noqa: BLE001 - engine not installed in this environment
            self.skipTest(f"proteorift_runner is not importable: {exc}")
        finally:
            if not had_output_dir and Path("output_dir").is_dir():
                shutil.rmtree("output_dir", ignore_errors=True)
        keys = {key for key, _ in widgets.UploadCard.MOD_CHOICES}
        self.assertEqual(keys, set(proteorift_runner.MOD_LETTERS))


def wait_until(predicate, timeout=5.0):
    """Process Qt events until predicate() is true or `timeout` seconds pass; returns predicate()."""
    end = time.monotonic() + timeout
    while not predicate() and time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.01)
    APP.processEvents()
    return predicate()


class FakeOllama:
    """A real local HTTP server speaking Ollama's streamed /api/chat (NDJSON, chunked), so the
    real ollama/httpx/httpcore code runs. Each request takes the next behavior from `script`,
    then `default`:
      ("hang",)                          accept and read the request, never answer
      ("reply", pieces, first_delay, gap) stream `pieces` as message content, then done
      ("stall", pieces)                  stream `pieces`, then go silent without finishing
      ("tool", code)                     one run_pandas_code tool call, then done
    `client_closed` counts held connections the client shut down (what makes Ollama stop)."""

    def __init__(self, test=None, default=("hang",)):
        self.script = []
        self.default = default
        self.requests = []
        self.client_closed = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._conns = []
        self._srv = socket.socket()
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(16)
        self._srv.settimeout(0.1)
        self.host = f"http://127.0.0.1:{self._srv.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()
        if test is not None:
            test.addCleanup(self.close)

    def close(self):
        self._stop.set()
        self._srv.close()
        for conn in self._conns:
            try:
                conn.close()
            except OSError:
                pass

    def _accept(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except (socket.timeout, OSError):
                continue
            self._conns.append(conn)
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _read_request(self, conn):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(65536)
            if not chunk:
                return None
            data += chunk
        head, body = data.split(b"\r\n\r\n", 1)
        length = 0
        for line in head.split(b"\r\n")[1:]:
            name, _, value = line.partition(b":")
            if name.strip().lower() == b"content-length":
                length = int(value.strip())
        while len(body) < length:
            chunk = conn.recv(65536)
            if not chunk:
                break
            body += chunk
        return json.loads(body or b"{}")

    def _send_chunk(self, conn, payload, headers=False):
        line = (json.dumps(payload) + "\n").encode()
        out = b""
        if headers:
            out += (b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
                    b"Transfer-Encoding: chunked\r\n\r\n")
        out += f"{len(line):x}\r\n".encode() + line + b"\r\n"
        conn.sendall(out)

    @staticmethod
    def _message(content="", done=False, tool_calls=None):
        message = {"role": "assistant", "content": content}
        if tool_calls:
            message["tool_calls"] = tool_calls
        return {"model": ollama_client.MODEL_NAME, "created_at": "2026-01-01T00:00:00Z",
                "message": message, "done": done}

    def _hold(self, conn):
        conn.settimeout(0.1)
        while not self._stop.is_set():
            try:
                if conn.recv(65536) == b"":
                    break
            except socket.timeout:
                continue
            except OSError:
                break
        else:
            return
        with self._lock:
            self.client_closed += 1

    def _handle(self, conn):
        try:
            request = self._read_request(conn)
            if request is None:
                return
            with self._lock:
                self.requests.append(request)
                behavior = self.script.pop(0) if self.script else self.default
            kind = behavior[0]
            if kind == "hang":
                self._hold(conn)
                return
            if kind == "tool":
                call = [{"function": {"name": "run_pandas_code", "arguments": {"code": behavior[1]}}}]
                self._send_chunk(conn, self._message(tool_calls=call), headers=True)
            else:
                pieces = behavior[1]
                first_delay = behavior[2] if len(behavior) > 2 else 0
                gap = behavior[3] if len(behavior) > 3 else 0
                if self._stop.wait(first_delay):
                    return
                for i, piece in enumerate(pieces):
                    if i and gap and self._stop.wait(gap):
                        return
                    self._send_chunk(conn, self._message(piece), headers=(i == 0))
                if kind == "stall":
                    self._hold(conn)
                    return
                if not pieces:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
            self._send_chunk(conn, self._message(done=True))
            conn.sendall(b"0\r\n\r\n")
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass


class ClientTests(unittest.TestCase):
    """ollama_client against a real local socket server (no Qt involved)."""

    def setUp(self):
        self.server = FakeOllama(self)
        p = patch.object(ollama_client, "_host", self.server.host)
        p.start()
        self.addCleanup(p.stop)

    def test_cancel_token_aborts_hanging_request(self):
        token = ollama_client.CancelToken()
        outcome = {}

        def request():
            try:
                list(ollama_client.stream_chat([{"role": "user", "content": "hi"}], should_stop=token))
            except Exception as exc:  # noqa: BLE001
                outcome["error"] = exc
            outcome["end"] = time.monotonic()

        thread = threading.Thread(target=request)
        thread.start()
        self.assertTrue(wait_until(lambda: self.server.requests, 5))
        start = time.monotonic()
        token.cancel()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertLess(outcome["end"] - start, 1.0)
        self.assertIsInstance(outcome["error"], ollama_client.RequestCancelled)
        # The HTTP connection really ended, so a real Ollama would stop generating.
        self.assertTrue(wait_until(lambda: self.server.client_closed == 1, 2))

    def test_cancelled_token_never_connects(self):
        token = ollama_client.CancelToken()
        token.cancel()
        with self.assertRaises(ollama_client.RequestCancelled):
            ollama_client.chat_once([{"role": "user", "content": "hi"}], should_stop=token)
        self.assertEqual(self.server.requests, [])

    def test_slow_valid_stream_is_not_cut_off(self):
        pieces = [f"p{i} " for i in range(8)]
        self.server.script = [("reply", pieces, 0.35, 0.3)]
        # Both limits are shorter than the whole reply (~2.5 s), but no single wait exceeds them.
        with patch.object(ollama_client, "FIRST_CHUNK_TIMEOUT_S", 0.6), patch.object(ollama_client, "CHUNK_GAP_TIMEOUT_S", 0.6):
            got = list(ollama_client.stream_chat([{"role": "user", "content": "hi"}]))
        self.assertEqual("".join(got), "".join(pieces))

    def test_long_reply_and_tool_call(self):
        pieces = [f"w{i} " for i in range(3000)]
        self.server.script = [("reply", pieces), ("tool", "print(1)")]
        self.assertEqual(ollama_client.chat_once([{"role": "user", "content": "hi"}]), "".join(pieces).strip())
        msg = ollama_client.chat_with_tools([{"role": "user", "content": "hi"}], [ollama_client.PANDAS_TOOL])
        self.assertEqual(msg.tool_calls[0].function.arguments, {"code": "print(1)"})

    def test_timeouts_raise_model_timeout(self):
        from proteomics_assistant.llm import ollama_manager
        for behavior, limit in ((("hang",), "FIRST_CHUNK_TIMEOUT_S"), (("stall", ["partial"]), "CHUNK_GAP_TIMEOUT_S")):
            with self.subTest(limit=limit):
                self.server.script = [behavior]
                start = time.monotonic()
                with patch.object(ollama_client, limit, 0.4), self.assertRaises(ollama_client.ModelTimeout) as ctx:
                    ollama_client.chat_once([{"role": "user", "content": "hi"}])
                self.assertLess(time.monotonic() - start, 3)
                self.assertIn("did not answer in time", ollama_manager.describe_failure(str(ctx.exception)))


class LiveStopTests(unittest.TestCase):
    """Real MainWindow, real workers and real ollama/httpx code against FakeOllama: Stop in every
    model phase must give control back within STOP_LIMIT_S and leave no trace."""

    STOP_LIMIT_S = 2.0
    timings = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.server = FakeOllama(self)
        patches = [
            patch.object(ollama_client, "_host", self.server.host),
            patch.object(main, "_load_analysis_target", return_value=(None, None)),
            patch.object(main, "_save_analysis_target"),
            patch.object(main.paths, "project_dir", return_value=self.root / "export"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.window = main.MainWindow()
        self.window.show()
        APP.processEvents()
        self.addCleanup(self.cleanup_window)

    def cleanup_window(self):
        w = self.window
        for worker in list(w._live_workers) + list(w._cancelled_threads):
            worker.cancel()
            worker.wait(5000)
        APP.processEvents()
        w.hide()
        w.deleteLater()
        APP.processEvents()

    def bubbles(self, role):
        return [b for b in self.window.findChildren(widgets.ChatBubble) if b.role == role]

    def send(self, text):
        self.window.input_line.setText(text)
        self.window._on_send_clicked()

    def analysis_folder(self):
        folder = paths.workspace_dir() / "runs_for_tests" / self.id().rsplit(".", 1)[-1]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "results.csv").write_text("a\n1\n", encoding="utf-8")
        self.window.context["analysis_dir"] = str(folder)
        return folder

    def stop_when(self, ready, phase, closes=1):
        w = self.window
        self.assertTrue(wait_until(ready, 10), f"{phase}: request never reached the server")
        self.assertTrue(w.busy)
        self.assertTrue(w.cancel_button.isVisible())
        start = time.monotonic()
        w._on_cancel_clicked()
        self.assertTrue(wait_until(lambda: not w.busy, 5), f"{phase}: still busy after Stop")
        elapsed = time.monotonic() - start
        self.timings[phase] = elapsed
        if os.environ.get("PA_TEST_TIMINGS"):
            print(f"\n[{phase}] UI usable {elapsed:.3f} s after Stop", file=sys.stderr)
        self.assertLess(elapsed, self.STOP_LIMIT_S)
        self.assertTrue(w.send_button.isEnabled())
        self.assertTrue(w.send_button.isVisible())
        self.assertFalse(w.cancel_button.isVisible())
        self.assertFalse(w.busy_indicator._timer.isActive())
        self.assertTrue(wait_until(lambda: not w._live_workers and not w._cancelled_threads, 2))
        self.assertEqual(self.bubbles("error"), [])
        if closes:
            self.assertTrue(wait_until(lambda: self.server.client_closed >= closes, 2),
                            f"{phase}: HTTP connection was not closed")

    def assert_next_message_works(self, tool_chat):
        w = self.window
        count = len(self.server.requests)
        self.server.script = [("reply", ["CHAT"]), ("reply", ["next ", "answer"])]
        self.server.default = ("hang",)
        before = len(w.history)
        self.send("next question")
        self.assertTrue(wait_until(lambda: not w.busy, 10))
        self.assertEqual(len(self.server.requests), count + 2)
        self.assertEqual(bool(self.server.requests[-1].get("tools")), tool_chat)
        self.assertEqual(w.history[before + 1:][-1], {"role": "assistant", "content": "next answer"})
        self.assertEqual(self.bubbles("error"), [])
        # Nothing from the stopped request arrived late.
        self.assertFalse(wait_until(lambda: len(self.server.requests) > count + 2, 0.3))

    def start_turn(self, note="[attached note]"):
        self.window.context["pending_target_note"] = note
        self.history_before = copy.deepcopy(self.window.history)
        self.send("hello")

    def assert_rolled_back(self, note="[attached note]"):
        self.assertEqual(self.window.history, self.history_before)
        self.assertEqual(self.window.context.get("pending_target_note"), note)

    def test_stop_during_routing(self):
        self.start_turn()
        self.stop_when(lambda: len(self.server.requests) >= 1, "routing")
        self.assertIsNotNone(self.server.requests[0]["options"].get("num_predict"))
        self.assert_rolled_back()
        self.assert_next_message_works(tool_chat=False)

    def test_stop_during_plain_chat(self):
        self.server.script = [("reply", ["CHAT"])]
        self.start_turn()
        self.stop_when(lambda: len(self.server.requests) >= 2, "plain chat")
        self.assert_rolled_back()
        self.assert_next_message_works(tool_chat=False)

    def test_stop_during_tool_chat_model_wait(self):
        self.analysis_folder()
        self.server.script = [("reply", ["CHAT"])]
        self.start_turn()
        self.stop_when(lambda: len(self.server.requests) >= 2, "tool chat (model)")
        self.assertTrue(self.server.requests[1].get("tools"))
        self.assert_rolled_back()
        self.assert_next_message_works(tool_chat=True)

    @unittest.skipUnless(Path("/usr/bin/sandbox-exec").exists(), "needs macOS sandbox-exec")
    def test_stop_during_tool_chat_sandbox_run(self):
        self.analysis_folder()
        self.server.script = [("reply", ["CHAT"]), ("tool", "open('partial.csv', 'w').write('a')\nwhile True:\n    pass")]
        started, results = [], []
        original = main.code_sandbox._run_subprocess

        def spy(*args, **kwargs):
            started.append(time.monotonic())
            result = original(*args, **kwargs)
            results.append(result)
            return result

        with patch.object(main.code_sandbox, "_run_subprocess", side_effect=spy):
            self.start_turn()
            # Stop once the subprocess has had time to enter its endless loop.
            self.stop_when(lambda: started and time.monotonic() - started[0] > 0.7,
                           "tool chat (sandbox)", closes=0)
        self.assertEqual(results[0][2], True)  # killed as cancelled, not timed out
        self.assertFalse(self.window.findChildren(widgets.AnalysisCard))
        self.assertEqual(len(self.server.requests), 2)  # nothing sent to the model after the stop
        self.assert_rolled_back()
        self.assert_next_message_works(tool_chat=True)

    def test_stop_during_correction_call(self):
        self.analysis_folder()
        self.server.script = [("reply", ["CHAT"]), ("reply", ["I saved missing.csv"])]
        self.start_turn()
        self.stop_when(lambda: len(self.server.requests) >= 3, "claim-guard correction")
        self.assertIn("Your last answer has a real problem", self.server.requests[2]["messages"][-1]["content"])
        self.assert_rolled_back()
        self.assertFalse(any("missing.csv" in b.text() for b in self.bubbles("assistant")))
        self.assert_next_message_works(tool_chat=True)

    def test_stop_during_result_explanation(self):
        w = self.window
        (self.root / "fdr_summary.json").write_text("{}", encoding="utf-8")
        result = {"success": True, "output_dir": str(self.root), "generated_files": ["fdr_summary.json"]}
        w.context["running_engine"] = "proteorift"
        w._set_busy(True)
        w._on_search_finished(result)
        self.history_before = copy.deepcopy(w.history)
        self.stop_when(lambda: len(self.server.requests) >= 1, "result explanation")
        self.assertEqual(w.history, self.history_before)
        self.assertEqual(len(w.findChildren(widgets.ResultsFolderCard)), 1)
        self.assert_next_message_works(tool_chat=True)

    def test_hanging_server_times_out_with_one_error(self):
        w = self.window
        cases = (
            ("FIRST_CHUNK_TIMEOUT_S", [], "routing"),
            ("CHUNK_GAP_TIMEOUT_S", [("reply", ["CHAT"]), ("stall", ["partial "])], "chat"),
        )
        for limit, script, phase in cases:
            with self.subTest(phase=phase):
                for bubble in self.bubbles("error"):
                    bubble.setParent(None)
                self.server.script = list(script)
                with patch.object(ollama_client, limit, 0.4):
                    self.send("hello")
                    self.assertTrue(wait_until(lambda: not w.busy, 5))
                errors = self.bubbles("error")
                self.assertEqual(len(errors), 1)
                self.assertIn("did not answer in time", errors[0].text())
                self.assertTrue(w.send_button.isEnabled())
                self.assertFalse(w.cancel_button.isVisible())

    def test_connection_refused_one_error(self):
        w = self.window
        with patch.object(ollama_client, "_host", DEAD_HOST):
            self.send("hello")
            self.assertTrue(wait_until(lambda: not w.busy, 10))
        errors = self.bubbles("error")
        self.assertEqual(len(errors), 1)
        self.assertIn("stopped responding", errors[0].text())
        self.assertTrue(w.send_button.isEnabled())

    def test_slow_valid_reply_completes_in_window(self):
        w = self.window
        pieces = [f"part{i} " for i in range(6)]
        self.server.script = [("reply", ["CHAT"]), ("reply", pieces, 0.35, 0.3)]
        with patch.object(ollama_client, "FIRST_CHUNK_TIMEOUT_S", 0.6), patch.object(ollama_client, "CHUNK_GAP_TIMEOUT_S", 0.6):
            self.send("hello")
            self.assertTrue(wait_until(lambda: not w.busy, 10))
        self.assertEqual(w.history[-1], {"role": "assistant", "content": "".join(pieces)})
        self.assertEqual(self.bubbles("error"), [])


_CLOSE_CHILD = r"""
import sys
sys.path.insert(0, sys.argv[2])
import test_reliability as t
from unittest.mock import patch
srv = t.FakeOllama()
patch.object(t.ollama_client, "_host", srv.host).start()
patch.object(t.main, "_load_analysis_target", return_value=(None, None)).start()
patch.object(t.main, "_save_analysis_target").start()
patch.object(t.main.QMessageBox, "question", return_value=t.main.QMessageBox.StandardButton.Yes).start()
w = t.main.MainWindow()
w.show()
w.input_line.setText("hello")
w._on_send_clicked()
assert t.wait_until(lambda: srv.requests, 10)
workers = list(w._live_workers)
if sys.argv[1] == "stop":
    w._on_cancel_clicked()
w.close()
print("running after close:", sum(x.isRunning() for x in workers), flush=True)
"""


class QuitTests(unittest.TestCase):
    def test_close_while_worker_finishing_does_not_abort(self):
        import subprocess
        for mode in ("stop", "no-stop"):
            with self.subTest(mode=mode):
                done = subprocess.run(
                    [sys.executable, "-c", _CLOSE_CHILD, mode, str(Path(__file__).resolve().parent)],
                    capture_output=True, text=True, timeout=60, cwd=TEMP_ROOT,
                    env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                )
                self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                self.assertIn("running after close: 0", done.stdout)


@unittest.skipUnless(Path("/usr/bin/sandbox-exec").exists(), "needs macOS sandbox-exec")
class SandboxCancelTests(unittest.TestCase):
    def test_stop_kills_subprocess_without_partial_output(self):
        from proteomics_assistant.sandbox import code_sandbox
        run_dir = paths.workspace_dir() / "sandbox_cancel_test"
        run_dir.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, run_dir, True)
        token = ollama_client.CancelToken()
        timer = threading.Timer(1.0, token.cancel)
        timer.start()
        self.addCleanup(timer.cancel)
        start = time.monotonic()
        result = code_sandbox.run_code(
            "print('partial output', flush=True)\nopen('partial.csv', 'w').write('a')\nwhile True:\n    pass",
            str(run_dir), should_stop=token)
        self.assertLess(time.monotonic() - start, 3)
        self.assertFalse(result["ok"])
        self.assertIn("cancelled", result["error"])
        self.assertNotIn("partial output", json.dumps(result))
        self.assertFalse(result.get("files_written"))
        # Without Stop the same sandbox still runs code normally.
        ok = code_sandbox.run_code("print(6 * 7)", str(run_dir), should_stop=ollama_client.CancelToken())
        self.assertTrue(ok["ok"], ok)
        self.assertIn("42", ok["stdout"])


class SandboxResultProtectionTests(unittest.TestCase):
    """Search results in a run folder are read-only for generated code; folders above the runs
    and a run's percolator/ are analyzed through a mirror. `random._os` stands in for code that
    gets past the static import check, so the OS sandbox itself is what is tested."""

    def setUp(self):
        from proteomics_assistant.sandbox import code_sandbox
        self.sandbox = code_sandbox
        self.ws = paths.workspace_dir()
        self.run = paths.engine_output_dir("specollate") / "runs" / "protection_test"
        (self.run / "percolator").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.run, True)
        self.addCleanup(shutil.rmtree, paths.analysis_mirrors_dir(), True)
        for name in ("fdr_summary.json", "target.pin", "decoy.pin", "percolator/percolator.target.peptides.txt"):
            (self.run / name).write_text("original")

    def test_working_dir_mapping(self):
        mirrors = paths.analysis_mirrors_dir().resolve()
        self.assertEqual(self.sandbox.working_dir_for(str(self.run)), (str(self.run.resolve()), []))
        self.assertEqual(self.sandbox.working_dir_for(str(self.run), "fdr_summary.json")[0], str(self.run.resolve()))
        spectra = paths.new_spectra_dir()
        self.addCleanup(shutil.rmtree, spectra, True)
        self.assertEqual(self.sandbox.working_dir_for(str(spectra))[0], str(spectra.resolve()))
        for source, picked in ((self.ws, None), (self.ws / "specollate", None), (self.run.parent, None),
                               (self.run / "percolator", "percolator.target.peptides.txt"), (mirrors, None)):
            work_dir, read_paths = self.sandbox.working_dir_for(str(source), picked)
            self.assertEqual(Path(work_dir).resolve().parent, mirrors, source)
            self.assertTrue(read_paths, source)
            self.assertNotIn("analyses", os.listdir(work_dir))
            self.assertNotIn(Path(work_dir).name, os.listdir(work_dir))

    @unittest.skipUnless(Path("/usr/bin/sandbox-exec").exists(), "needs macOS sandbox-exec")
    def test_results_are_read_only_in_run_folder(self):
        for code in ("open('fdr_summary.json', 'w').write('99999')",
                     "import random; random._os.unlink('percolator/percolator.target.peptides.txt')",
                     "import random; random._os.rename('target.pin', 'moved.pin')",
                     "open('percolator/new.txt', 'w').write('x')",
                     "import random; o = random._os; o.rename(o.getcwd(), o.getcwd() + '_moved')"):
            result = self.sandbox.run_code(code, str(self.run))
            self.assertFalse(result["ok"], code)
            self.assertIn("PermissionError", result["stderr"], code)
        for name in ("fdr_summary.json", "target.pin", "decoy.pin", "percolator/percolator.target.peptides.txt"):
            self.assertEqual((self.run / name).read_text(), "original", name)
        self.assertEqual(os.listdir(self.run / "percolator"), ["percolator.target.peptides.txt"])
        for _ in range(2):  # a new file, then overwriting the model's own file
            ok = self.sandbox.run_code("open('filtered.csv', 'w').write('a'); print('saved')", str(self.run))
            self.assertTrue(ok["ok"], ok)
            self.assertEqual(ok["files_written"], ["filtered.csv"])

    @unittest.skipUnless(Path("/usr/bin/sandbox-exec").exists(), "needs macOS sandbox-exec")
    def test_mirrors_cannot_change_the_runs(self):
        cases = ((paths.engine_output_dir("specollate"), None, "runs"),
                 (self.run / "percolator", "percolator.target.peptides.txt", "percolator.target.peptides.txt"))
        for source, picked, link in cases:
            work_dir, read_paths = self.sandbox.working_dir_for(str(source), picked)
            moved = self.sandbox.run_code(
                f"import random; o = random._os; o.rename(o.path.realpath({link!r}), o.path.realpath({link!r}) + '_x')",
                work_dir, read_paths=read_paths)
            self.assertFalse(moved["ok"], source)
            self.assertIn("PermissionError", moved["stderr"])
            saved = self.sandbox.run_code(
                "import random; print(len(random._os.listdir('.'))); open('plot.png', 'wb').write(b'x')",
                work_dir, read_paths=read_paths)
            self.assertTrue(saved["ok"], saved)
            self.assertEqual(saved["files_written"], ["plot.png"])
        self.assertEqual((self.run / "percolator/percolator.target.peptides.txt").read_text(), "original")


class StrictGuardTests(unittest.TestCase):
    def setUp(self):
        self.run = make_run_dir(self, "full_table.csv", "spectrum_1547.png", "older/plot.png", "picked.csv")
        self.known = claim_guard.KnownFiles(work_dir=str(self.run), analysis_file=str(self.run / "picked.csv"))

    def violations(self, text, written=(), known=None):
        return claim_guard.find_violations(text, set(written), known or self.known)

    def test_fabricated_names_are_violations(self):
        for text in (
            "Here is the plot: missing.png", "missing.png is shown below.",
            "The chart missing.png shows the q-value distribution.", "Your table is ready in `missing.csv`.",
            "I stored the results in missing.csv.", "You can find the saved table in missing.csv.",
            "I previously saved missing.csv.", "Saved: missing.csv", "[table](missing.csv)",
            "See full_table.csv and missing.csv for details.", "Open 'missing.jpeg' to view it.",
        ):
            with self.subTest(text=text):
                found = self.violations(text)
                self.assertEqual(len(found), 1, found)
                self.assertIn("missing.", found[0])

    def test_known_names_pass(self):
        written = {"spectrum_1547.png"}
        for text in (
            "I read your file picked.csv", "The earlier chart older/plot.png shows the trend.",
            "I saved spectrum_1547.png", "I saved ./spectrum_1547.png",
            f"I saved the plot to {self.run}/spectrum_1547.png",
            f"I saved the plot to {os.path.realpath(self.run)}/spectrum_1547.png",
            "I previously saved full_table.csv.", "See full_table.csv for all rows.",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.violations(text, written), [])
        # The selected file is known by its own path, even when it lives outside the work folder.
        elsewhere = make_run_dir(self, "selected.csv")
        known = claim_guard.KnownFiles(work_dir=str(self.run), analysis_file=str(elsewhere / "selected.csv"))
        self.assertEqual(self.violations("I read your file selected.csv", known=known), [])

    def test_second_rule_creation_claim(self):
        for text in ("I saved full_table.csv.", "full_table.csv was created.", "I generated older/plot.png"):
            with self.subTest(text=text):
                self.assertEqual(len(self.violations(text)), 1)
        self.assertEqual(self.violations("full_table.csv has all rows."), [])

    def test_negated_saves(self):
        for text in ("I couldn't save missing.csv because of an error.", "I wasn't able to save missing.csv.",
                     "Saving missing.csv failed.", "I could not save missing.csv.", "I was unable to save missing.csv.",
                     "I failed to save missing.csv.", "I didn't create missing.png.",
                     "I was not able to save missing.csv."):
            with self.subTest(text=text):
                self.assertEqual(self.violations(text), [])
        # A negated mention does not excuse a second, positive mention of the same file.
        self.assertTrue(self.violations("I couldn't save missing.csv. Here it is: missing.csv"))
        # Known but not written this turn: "I couldn't save" is not a claim either.
        self.assertEqual(self.violations("I couldn't save full_table.csv again."), [])

    def test_path_policies(self):
        outside = make_run_dir(self, "outside.csv", "secret.csv")
        (self.run.parent / "outside.csv").write_text("x", encoding="utf-8")
        self.addCleanup((self.run.parent / "outside.csv").unlink)
        (self.run / "escape.csv").symlink_to(outside / "secret.csv")
        for text in ("I read ../outside.csv", f"I read {outside}/outside.csv", "I read escape.csv",
                     f"I read {self.run}/../{self.run.parent.name}/outside.csv"):
            with self.subTest(text=text):
                self.assertTrue(self.violations(text))
        # A mirror link to the user's real source file (a read_paths entry) is known.
        mirror = make_run_dir(self)
        (mirror / "secret.csv").symlink_to(outside / "secret.csv")
        known = claim_guard.KnownFiles(work_dir=str(mirror), source_paths=[str(outside / "secret.csv")])
        self.assertEqual(self.violations("I read secret.csv", known=known), [])
        self.assertEqual(self.violations(f"I read {outside}/secret.csv", known=known), [])
        # A folder mirror: files of the mirrored source folder are known, files beside it are not.
        known = claim_guard.KnownFiles(work_dir=str(mirror), source_paths=[str(outside)])
        self.assertEqual(self.violations("I read outside.csv", known=known), [])
        self.assertTrue(self.violations("I read ../outside.csv", known=known))
        # Same basename written in two subfolders: a bare name is ambiguous, full paths are fine.
        written = {"one/a.csv", "two/a.csv"}
        self.assertTrue(self.violations("I saved a.csv", written))
        self.assertEqual(self.violations("I saved one/a.csv and two/a.csv", written), [])
        self.assertEqual(self.violations(f"I saved {self.run}/two/a.csv", written), [])

    def test_case_sensitive_policy(self):
        self.assertTrue(self.violations("I saved Spectrum_1547.png", {"spectrum_1547.png"}))
        self.assertTrue(self.violations("See Full_Table.csv for all rows."))
        self.assertEqual(self.violations("See full_table.csv for all rows."), [])

    def test_markdown_rules_unchanged(self):
        self.assertTrue(self.violations("![plot](spectrum_1547.png)", {"spectrum_1547.png"}))
        self.assertTrue(self.violations("| a | b |\n| - | - |"))


class GuardWorkerTests(unittest.TestCase):
    """End to end through ToolChatWorker with the model stubbed at chat_with_tools/chat_once."""

    def run_turn(self, first, corrections):
        run = make_run_dir(self, "results.csv")
        worker = workers.ToolChatWorker([{"role": "user", "content": "analyze"}], str(run),
                                        analysis_file=str(run / "results.csv"))
        emitted, requests = [], []
        worker.finished_ok.connect(lambda text, additions: emitted.append(text))
        replies = iter(corrections)

        def once(messages, **kwargs):
            requests.append(copy.deepcopy(messages))
            return next(replies)

        with patch.object(workers, "chat_with_tools", return_value=types.SimpleNamespace(content=first, tool_calls=[])), \
                patch.object(workers, "chat_once", side_effect=once):
            worker.run()
        return emitted, requests

    def test_correct_reply_needs_no_correction(self):
        emitted, requests = self.run_turn("Your file results.csv has 1 row.", [])
        self.assertEqual((emitted, requests), (["Your file results.csv has 1 row."], []))

    def test_fabrication_gets_exactly_one_correction(self):
        emitted, requests = self.run_turn("Here is the plot: missing.png", ["Nothing was saved this turn."])
        self.assertEqual(len(requests), 1)
        note = requests[0][-1]["content"]
        self.assertIn("missing.png", note)
        self.assertIn("The user's selected file is: results.csv.", note)
        self.assertIn("Only name files from that list", note)
        self.assertEqual(emitted, ["Nothing was saved this turn."])

    def test_second_fabrication_falls_back(self):
        emitted, requests = self.run_turn("Saved: missing.csv", ["Your table is ready in `missing.csv`."])
        self.assertEqual(len(requests), 1)
        self.assertEqual(emitted, ["Files actually saved this turn: (nothing was saved this turn)."])


class IsolationTests(unittest.TestCase):
    def test_app_folders_are_temporary(self):
        for folder in (paths.data_dir(), paths.cache_dir(), paths.logs_dir(), paths.workspace_dir(),
                       main.ANALYSIS_STATE_PATH, paths.default_project_dir()):
            self.assertTrue(str(folder).startswith(TEMP_ROOT), folder)
        self.assertEqual(ollama_client._host, DEAD_HOST)


class ScientificTests(unittest.TestCase):
    def test_counts_and_composed_prompts(self):
        psms = [{"q": q, "score": 1., "peptide": peptide, "proteins": ["P"]} for q, peptide in ((.001, "AAA"), (.002, "AAA"), (.003, "BBB"), (.2, "CCC"))]
        summary = fdr._summarize(psms, [])
        self.assertEqual((summary["confident_target_ids"], summary["unique_peptides"]), (3, 2))
        self.assertEqual(fdr._summarize([], [])["confident_target_ids"], 0)
        self.assertEqual(fdr._summarize([{**psms[0], "q": .04}], [])["reported_at_q_value"], .05)
        for prompt in ollama_client.RESULT_EXPLAIN_SYSTEM_PROMPTS.values():
            self.assertNotIn("we confidently identified N peptides", prompt)
            self.assertIn("passing target PSMs", prompt)
        self.assertNotIn("one row per confidently distinct peptide", ollama_client.ANALYSIS_DEFAULT_FILES)

    def test_complete_summaries_equal_original(self):
        import subprocess
        original = subprocess.check_output(["git", "show", "HEAD:src/proteomics_assistant/search/percolator_runner.py"], text=True)
        namespace = {"__name__": "baseline_percolator"}
        exec(compile(original, "baseline_percolator", "exec"), namespace)
        for qs in ([], [.001, .002, .003, .2], [.04, .08, .3], [.3]):
            psms = [{"q": q, "score": float(i), "peptide": "AAA" if i < 2 else "BBB", "proteins": ["P"]} for i, q in enumerate(qs)]
            self.assertEqual(fdr._summarize(psms, [0., -1.]), namespace["_summarize"](psms, [0., -1.]))


if __name__ == "__main__":
    unittest.main()
