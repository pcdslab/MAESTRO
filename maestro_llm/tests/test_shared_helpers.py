"""Offline tests for the shared helpers that replaced duplicated code. From desktop_app/:

    python3 -m unittest discover -s tests -v

Each test pins the behaviour the old inline copies had (messages, edge cases), so a later
change to one helper cannot silently change what its callers do.
"""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

TEMP_ROOT = tempfile.mkdtemp(prefix="pa_helper_tests_")

from proteomics_assistant.core import paths  # noqa: E402

# Redirect the app folders unless test_reliability.py (imported first by discover) already did.
if paths._location.__module__ == paths.__name__:
    _fake_root = Path(TEMP_ROOT) / "app_locations"
    paths._location = lambda kind: _fake_root / kind.name

from proteomics_assistant.core import engines, json_files, processes, real_paths, run_history, verified_download  # noqa: E402
from proteomics_assistant.llm import ollama_client, ollama_manager, workers  # noqa: E402
from proteomics_assistant.sandbox import claim_guard, code_sandbox  # noqa: E402
from proteomics_assistant.search import crux_manager, search_common  # noqa: E402

_app = QApplication.instance() or QApplication([])


def tearDownModule():
    shutil.rmtree(TEMP_ROOT, ignore_errors=True)


class VerifiedDownloadTests(unittest.TestCase):
    def _mismatch(self, *args, **kwargs):
        raise verified_download.ChecksumMismatch("deadbeef")

    def test_ollama_message_unchanged(self):
        with patch.object(verified_download, "download", self._mismatch):
            with self.assertRaises(RuntimeError) as ctx:
                ollama_manager._download_verified("https://x/o.tgz", Path("o.tgz"), "abc", None)
        self.assertEqual(
            str(ctx.exception),
            "Downloaded file from https://x/o.tgz failed the SHA-256 check (got deadbeef, "
            "expected abc). It was deleted and not used.",
        )
        self.assertIsNone(ctx.exception.__cause__)

    def test_crux_message_unchanged(self):
        with patch.object(verified_download, "download", self._mismatch):
            with self.assertRaises(RuntimeError) as ctx:
                crux_manager._download_verified(Path("c.zip"))
        self.assertEqual(
            str(ctx.exception),
            "The downloaded Crux archive failed the SHA-256 check (got deadbeef, "
            f"expected {crux_manager.ARCHIVE_SHA256}). It was deleted and not installed.",
        )

    def test_success_passes_arguments_through(self):
        calls = []
        with patch.object(verified_download, "download", lambda *a: calls.append(a)):
            verified_download.download_checked("u", Path("d"), "sha", "msg", progress=print)
        self.assertEqual(calls, [("u", Path("d"), "sha", print)])

    def test_other_errors_are_not_wrapped(self):
        def fail(*a):
            raise OSError("network down")

        with patch.object(verified_download, "download", fail):
            with self.assertRaises(OSError):
                verified_download.download_checked("u", Path("d"), "sha", "msg")


class TerminateThenKillTests(unittest.TestCase):
    def test_polite_exit(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        processes.terminate_then_kill(proc, grace=5)
        self.assertIsNotNone(proc.poll())

    def test_kill_when_sigterm_ignored(self):
        code = "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(30)"
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        proc.stdout.readline()  # SIGTERM handler is installed
        started = time.monotonic()
        processes.terminate_then_kill(proc, grace=0.3, kill_wait=5)
        self.assertEqual(proc.returncode, -9)
        self.assertLess(time.monotonic() - started, 5)
        proc.stdout.close()


class PathsTests(unittest.TestCase):
    def test_is_inside_workspace(self):
        ws = paths.workspace_dir()
        inner = ws / "specollate" / "runs" / "x"
        inner.mkdir(parents=True, exist_ok=True)
        self.assertTrue(paths.is_inside_workspace(inner))
        self.assertTrue(paths.is_inside_workspace(ws))
        self.assertFalse(paths.is_inside_workspace(ws, include_root=False))
        self.assertTrue(paths.is_inside_workspace(inner, include_root=False))
        self.assertFalse(paths.is_inside_workspace(Path(TEMP_ROOT)))
        # A link inside the workspace that points outside it is outside.
        link = ws / "outside_link"
        link.unlink(missing_ok=True)
        link.symlink_to(TEMP_ROOT)
        try:
            self.assertFalse(paths.is_inside_workspace(link))
        finally:
            link.unlink()
        self.assertEqual(code_sandbox.is_inside_workspace(ws), paths.is_inside_workspace(ws))

    def test_discard_run_dir_never_deletes_workspace_root(self):
        self.assertIsNone(search_common.discard_run_dir(paths.workspace_dir()))
        self.assertTrue(paths.workspace_dir().is_dir())

    def test_set_setting_round_trip(self):
        paths.set_setting("helper_test_key", True)
        self.assertTrue(paths.settings().value("helper_test_key", False, type=bool))
        paths.set_project_dir(Path(TEMP_ROOT) / "proj")
        self.assertEqual(paths.project_dir(), Path(TEMP_ROOT) / "proj")

    def test_run_timestamp_shared_with_run_history(self):
        self.assertEqual(run_history._TIMESTAMP_FORMAT, paths.RUN_TIMESTAMP_FORMAT)
        run_dir = paths.new_run_dir("proteorift")
        try:
            datetime.strptime(run_dir.name, paths.RUN_TIMESTAMP_FORMAT)
            listed = [e.run_dir for e in run_history.list_recent_runs()]
            self.assertIn(run_dir, listed)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)


class JsonAndHistoryTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=TEMP_ROOT))

    def test_read_json(self):
        f = self.dir / "a.json"
        self.assertIsNone(json_files.read_json(f))
        self.assertIs(json_files.read_json(f, json_files.MISSING), json_files.MISSING)
        f.write_text("{bad", encoding="utf-8")
        self.assertIs(json_files.read_json(f, json_files.MISSING), json_files.MISSING)
        f.write_text("null", encoding="utf-8")
        self.assertIsNone(json_files.read_json(f, json_files.MISSING))
        f.write_text('{"x": "é"}', encoding="utf-8")
        self.assertEqual(json_files.read_json(f), {"x": "é"})

    def test_has_fdr(self):
        f = self.dir / "fdr_summary.json"
        self.assertFalse(run_history._has_fdr(self.dir))
        f.write_text("not json", encoding="utf-8")
        self.assertFalse(run_history._has_fdr(self.dir))
        f.write_text('{"available": false}', encoding="utf-8")
        self.assertFalse(run_history._has_fdr(self.dir))
        f.write_text('{"available": true}', encoding="utf-8")
        self.assertTrue(run_history._has_fdr(self.dir))

    def test_engine_registry_is_consistent(self):
        from proteomics_assistant.ui import main

        self.assertEqual(set(engines.ENGINE_KEYS), set(main._SEARCH_FUNCTIONS))
        self.assertEqual(set(engines.ENGINE_KEYS), set(ollama_client.RESULT_EXPLAIN_SYSTEM_PROMPTS))
        self.assertEqual(set(engines.ENGINE_KEYS), set(run_history._ENGINE_OUTPUT_DIRS))
        self.assertIs(main.ENGINE_NAMES, engines.DISPLAY_NAMES)
        self.assertIn(engines.DEFAULT_ENGINE, engines.ENGINE_KEYS)


class RealPathTests(unittest.TestCase):
    def test_abs_and_real_paths(self):
        real = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        link = real.parent / (real.name + "_link")
        link.symlink_to(real)
        got = real_paths.abs_and_real_paths([str(link), "", None, str(link), real])
        self.assertEqual(got, [str(link), os.path.realpath(real)] if str(real) == os.path.realpath(real)
                         else [str(link), os.path.realpath(real), str(real)])
        target = [str(link)]
        real_paths.abs_and_real_paths([link], into=target)
        self.assertEqual(target, [str(link), os.path.realpath(real)])
        self.assertEqual(code_sandbox._with_real([link]), real_paths.abs_and_real_paths([link]))

    def test_claim_guard_resolver_roots(self):
        real = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        (real / "f.csv").write_text("a\n1\n")
        resolver = claim_guard._Resolver(set(), claim_guard.KnownFiles(work_dir=str(real), source_paths=[str(real / "f.csv"), str(real)]))
        self.assertEqual(resolver.work_roots, real_paths.abs_and_real_paths([real]))
        self.assertEqual(resolver.source_dirs, real_paths.abs_and_real_paths([real]))
        self.assertEqual(resolver.source_files, real_paths.abs_and_real_paths([real / "f.csv"]))
        empty = claim_guard._Resolver(set(), claim_guard.KnownFiles())
        self.assertEqual(empty.work_roots, [])

    def test_file_mtimes(self):
        d = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        (d / "sub").mkdir()
        (d / "sub" / "a.txt").write_text("x")
        snap = code_sandbox._file_mtimes(d)
        self.assertEqual(list(snap), [Path("sub/a.txt")])
        self.assertEqual(snap[Path("sub/a.txt")], (d / "sub" / "a.txt").stat().st_mtime_ns)


class LlmHelperTests(unittest.TestCase):
    def test_chat_options(self):
        self.assertEqual(ollama_client._chat_options(), {"num_ctx": ollama_client.NUM_CTX})
        self.assertEqual(ollama_client._chat_options(8), {"num_ctx": ollama_client.NUM_CTX, "num_predict": 8})
        self.assertIsNot(ollama_client._chat_options(), ollama_client._chat_options())

    def test_get_local_json_and_version(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                body = json.dumps({"version": "0.12.3"} if self.path == "/api/version" else {"models": []}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            self.assertEqual(ollama_manager._get_local_json(host, "/api/ps"), {"models": []})
            self.assertEqual(ollama_manager._server_version(host), (0, 12, 3))
        finally:
            server.shutdown()
            server.server_close()
        self.assertIsNone(ollama_manager._server_version(host))  # nothing listening any more

    def test_attachment_note_is_stripped(self):
        pattern = workers.ToolChatWorker._ATTACHMENT_NOTE
        for note in (
            f"{workers.ATTACHMENT_NOTE_PREFIX} /tmp/run_2026-11-08_10-00-00. Any earlier reply ...]",
            f'{workers.ATTACHMENT_NOTE_PREFIX} /x (a past specollate run). This run\'s real fdr_summary.json: {{"n": 12}}]',
        ):
            self.assertEqual(pattern.sub("", f"{note}\n\nplot scan 1234"), "plot scan 1234")
        self.assertEqual(pattern.sub("", "plot scan 1234"), "plot scan 1234")
        self.assertEqual(workers.ATTACHMENT_NOTE_PREFIX, "[I just attached a new analysis target:")


class RunnerHelperTests(unittest.TestCase):
    def test_merge_params(self):
        defaults = {"a": 1, "b": 2}
        self.assertEqual(search_common.merge_params(defaults, None), {"a": 1, "b": 2})
        self.assertEqual(search_common.merge_params(defaults, {"b": 5}), {"a": 1, "b": 5})
        self.assertEqual(defaults, {"a": 1, "b": 2})

    def test_remove_temp_folders(self):
        a = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        b = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        search_common.remove_temp_folders(a, None, b, Path(TEMP_ROOT) / "never_existed")
        self.assertFalse(a.exists() or b.exists())

    def test_finish_run_adds_params_and_clears_current_run(self):
        run_dir = paths.new_run_dir("specollate")
        (run_dir / "out.txt").write_text("x")
        search_common.current_run_dir = run_dir
        result = search_common.finish_run(run_dir, "cpu", time.time(), None, "note", sample_used=True, pins=None, params={"k": 1})
        self.assertIsNone(search_common.current_run_dir)
        self.assertEqual(result["search_params"], {"k": 1})
        self.assertEqual(result["generated_files"], ["out.txt"])
        self.assertTrue(result["success"] and result["sample_data_used"])
        self.assertEqual(result["note"], "note")
        shutil.rmtree(run_dir)


class SpeCollateRunnerTests(unittest.TestCase):
    """The real runner module (test_reliability.py replaces it with stubs), with the engine mocked."""

    @classmethod
    def setUpClass(cls):
        try:
            from proteomics_assistant.search import specollate_runner
        except Exception as exc:  # noqa: BLE001 - engine not installed in this environment
            raise unittest.SkipTest(f"specollate is not importable: {exc}")
        cls.runner = specollate_runner

    def _run(self, fn, *args):
        seen = {}

        def fake_fallback(device, invoke):
            seen["stages"] = [p for p in paths.temp_dir().iterdir() if p.name.startswith(("specollate_stage_", "specollate_patch_"))]
            return "cpu", None, None

        with patch.object(self.runner, "_run_with_mps_fallback", fake_fallback), \
                patch.object(self.runner.specollate_patch, "apply", lambda folder: None):
            result = fn(*args)
        return result, seen

    def test_user_files_run(self):
        d = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        (d / "s.mgf").write_text("BEGIN IONS\nEND IONS\n")
        (d / "p.fasta").write_text(">p\nPEPTIDE\n")
        result, seen = self._run(self.runner.run_specollate, str(d / "s.mgf"), str(d / "p.fasta"), {"charge": 3})
        self.assertEqual(result["search_params"], {**self.runner.DEFAULT_SEARCH_PARAMS, "charge": 3})
        self.assertTrue(result["success"])
        self.assertTrue(Path(result["output_dir"]).is_dir())  # kept: only a failed run's empty folder is removed
        shutil.rmtree(result["output_dir"])
        self.assertTrue(seen["stages"])
        self.assertFalse(any(p.exists() for p in seen["stages"]))  # staging cleaned up

    def test_sample_run(self):
        result, seen = self._run(self.runner.run_specollate_sample, None)
        self.assertEqual(result["search_params"], self.runner.DEFAULT_SEARCH_PARAMS)
        self.assertTrue(result["sample_data_used"])
        self.assertFalse(any(p.exists() for p in seen["stages"]))

    def test_bad_extension(self):
        result = self.runner.run_specollate("a.txt", "b.fasta")
        self.assertFalse(result["success"])


def _import_proteorift(module_name: str):
    """Import a module that loads proteorift (which mkdirs ./output_dir), removing that folder again."""
    had_output_dir = Path("output_dir").exists()
    try:
        return __import__(module_name, fromlist=["_"])
    finally:
        if not had_output_dir and Path("output_dir").is_dir():
            shutil.rmtree("output_dir", ignore_errors=True)


class ProteoRiftRunnerTests(unittest.TestCase):
    """The real runner module (test_reliability.py replaces it with stubs), with the engine mocked."""

    @classmethod
    def setUpClass(cls):
        try:
            cls.runner = _import_proteorift("proteomics_assistant.search.proteorift_runner")
        except Exception as exc:  # noqa: BLE001 - engine not installed in this environment
            raise unittest.SkipTest(f"proteorift_runner is not importable: {exc}")
        if cls.runner.ProteoRiftSearch is None:
            raise unittest.SkipTest(f"proteorift is not importable: {cls.runner._IMPORT_ERROR}")

    def _run_sample(self, search_params):
        searcher_class = MagicMock()
        searcher_class.return_value.search.return_value = {"target_pin": "t.pin", "decoy_pin": "d.pin"}

        def fake_fallback(device, invoke):
            invoke("cpu")
            return "cpu", None, None

        with patch.object(self.runner, "_run_with_mps_fallback", fake_fallback), \
                patch.object(self.runner, "ProteoRiftSearch", searcher_class), \
                patch.object(self.runner.bundled_assets, "proteorift_weights", lambda: ("p.pt", "s.pt")), \
                patch.object(self.runner.bundled_assets, "sample_data", lambda: {"mgf_dir": "m", "peptide_db": "f"}), \
                patch.object(search_common.percolator_runner, "run_percolator", lambda *a: {"available": False}):
            result = self.runner.run_proteorift_sample(search_params)
        if result["output_dir"]:
            shutil.rmtree(result["output_dir"], ignore_errors=True)
        return result, searcher_class

    def test_default_params_search_without_mods(self):
        result, searcher_class = self._run_sample(None)
        self.assertTrue(result["success"])
        self.assertEqual(searcher_class.call_args.kwargs["mods"], [])
        self.assertEqual(result["search_params"]["mods"], [])

    def test_phospho_maps_to_its_letter(self):
        result, searcher_class = self._run_sample({"mods": ["phospho"]})
        self.assertTrue(result["success"])
        self.assertEqual(searcher_class.call_args.kwargs["mods"], ["p"])
        self.assertEqual(result["search_params"]["mods"], ["phospho"])

    def test_several_mods_map_to_their_letters(self):
        result, searcher_class = self._run_sample({"mods": ["oxidation", "acetyl", "phospho"]})
        self.assertTrue(result["success"])
        self.assertEqual(searcher_class.call_args.kwargs["mods"], ["o", "a", "p"])
        self.assertEqual(result["search_params"]["mods"], ["oxidation", "acetyl", "phospho"])

    def test_repeated_mod_is_passed_once(self):
        result, searcher_class = self._run_sample({"mods": ["phospho", "oxidation", "phospho"]})
        self.assertTrue(result["success"])
        self.assertEqual(searcher_class.call_args.kwargs["mods"], ["p", "o"])

    def test_unknown_or_malformed_mods_are_refused_before_the_search(self):
        for mods in (["methyl"], ["oxidation", "methyl"], "oxidation"):
            with self.subTest(mods=mods):
                result, searcher_class = self._run_sample({"mods": mods})
                self.assertFalse(result["success"])
                self.assertEqual(result["output_dir"], "")
                self.assertIn("mod", result["error"])
                searcher_class.assert_not_called()

    def test_user_files_run_refuses_an_unknown_mod(self):
        with patch.object(self.runner, "ProteoRiftSearch") as searcher_class:
            result = self.runner.run_proteorift("a.mgf", "b.fasta", {"mods": ["oxidation", "methyl"]})
        self.assertFalse(result["success"])
        searcher_class.assert_not_called()


class VendoredProteoRiftSearchTests(unittest.TestCase):
    """src/proteorift/search.py: the mods argument, use_mods in the config file and config.Mods."""

    @classmethod
    def setUpClass(cls):
        try:
            cls.search = _import_proteorift("proteorift.search")
        except Exception as exc:  # noqa: BLE001 - torch/proteorift not installed in this environment
            raise unittest.SkipTest(f"proteorift is not importable: {exc}")
        cls.config = cls.search.config

    def _searcher(self, mods):
        searcher = self.search.ProteoRiftSearch(device="cpu", mods=mods)
        searcher.model_paths = ("p.pt", "s.pt")  # no download
        return searcher

    def _config_text(self, searcher) -> str:
        config_file = searcher._create_config_file("m", "prep", "pep", "out")
        try:
            return Path(config_file).read_text()
        finally:
            os.unlink(config_file)

    def test_use_mods_follows_the_mods_argument(self):
        no_mods = self._config_text(self._searcher(None))
        self.assertEqual(no_mods.count("use_mods: False"), 2)
        self.assertNotIn("use_mods: True", no_mods)
        oxidation = self._config_text(self._searcher(["o"]))
        self.assertEqual(oxidation.count("use_mods: True"), 2)
        self.assertNotIn("use_mods: False", oxidation)

    def test_unknown_letter_raises(self):
        with self.assertRaises(ValueError):
            self.search.ProteoRiftSearch(device="cpu", mods=["x"])

    def test_config_mods_is_narrowed_during_search_and_restored_after_an_error(self):
        full = list(self.config.Mods)
        seen = []

        def failing_run(**kwargs):
            seen.append(list(self.config.Mods))
            raise RuntimeError("boom")

        d = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        searcher = self._searcher(["p"])
        with patch.object(searcher, "_preprocess_spectra", lambda *a: None), \
                patch.object(self.search.run_search, "run_specollate_par", failing_run), \
                patch.object(self.search.tempfile, "NamedTemporaryFile",
                             lambda **kw: open(d / "config.ini", "w")):
            with self.assertRaises(RuntimeError):
                searcher.search(mgf_dir=str(d), peptide_db=str(d), output_dir=str(d / "out"), prep_dir=str(d / "prep"))
        self.assertEqual(seen, [[mod for mod in full if mod["mod_char"] == "p"]])
        self.assertEqual(self.config.Mods, full)
        shutil.rmtree(d)


class VendoredEmbeddingCollectionTests(unittest.TestCase):
    """dbsearch.runSpeCollateModel joins the per-batch embeddings once instead of on every batch;
    the result must be exactly what the old growing torch.cat produced."""

    @classmethod
    def setUpClass(cls):
        try:
            cls.dbsearch = _import_proteorift("proteorift.src.atlespredict.dbsearch")
        except Exception as exc:  # noqa: BLE001 - torch/proteorift not installed in this environment
            raise unittest.SkipTest(f"proteorift is not importable: {exc}")
        import torch
        cls.torch = torch

    def _model(self):
        torch = self.torch
        weights = torch.Generator().manual_seed(0)
        projection = torch.rand(80000, 4, generator=weights)
        calls = []

        def model(batch, data_type):
            calls.append(data_type)
            if data_type == "specs":
                return [batch[0] @ projection]
            return [torch.stack((batch[1].sum(1), batch[2].sum(1), batch[1][:, 0], batch[2][:, -1]), 1).float()]

        return model, calls

    def _old_loop(self, loader, model, in_type):
        # The previous implementation, kept here as the reference.
        torch = self.torch
        out_out = torch.Tensor().cpu()
        for batch in loader:
            if in_type == "specs":
                batch[0] = torch.nn.functional.pad(batch[0], (0, 30000), "constant", 0.0)
            out_out = torch.cat((out_out, model(batch, data_type=in_type)[0].to("cpu")), dim=0)
        return out_out

    def _pep_batches(self, sizes):
        torch = self.torch
        g = torch.Generator().manual_seed(1)
        return [[torch.rand(n), torch.randint(1, 25, (n, 12), generator=g), torch.randint(1, 25, (n, 12), generator=g)]
                for n in sizes]

    def test_peptide_embeddings_match_the_old_loop(self):
        for sizes in ([5], [3, 3, 2], [2048, 2048, 7]):
            with self.subTest(sizes=sizes):
                model, _ = self._model()
                expected = self._old_loop(self._pep_batches(sizes), model, "peps")
                got = self.dbsearch.runSpeCollateModel(self._pep_batches(sizes), model, "peps", "cpu")
                self.assertEqual(tuple(got.shape), (sum(sizes), 4))
                self.assertTrue(self.torch.equal(got, expected))
                self.assertEqual(got.device.type, "cpu")

    def test_spectrum_embeddings_match_the_old_loop(self):
        torch = self.torch
        g = torch.Generator().manual_seed(2)

        def batches():
            g.manual_seed(2)
            return [[torch.rand(n, 50000, generator=g), torch.zeros(n)] for n in (4, 1)]

        model, _ = self._model()
        expected = self._old_loop(batches(), model, "specs")
        got = self.dbsearch.runSpeCollateModel(batches(), model, "specs", "cpu")
        self.assertTrue(torch.equal(got, expected))

    def test_empty_loader_returns_an_empty_tensor_like_before(self):
        model, calls = self._model()
        got = self.dbsearch.runSpeCollateModel([], model, "peps", "cpu")
        self.assertEqual(got.numel(), 0)
        self.assertEqual(got.dtype, self._old_loop([], model, "peps").dtype)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
