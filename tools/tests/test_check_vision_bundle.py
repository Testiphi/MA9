from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from tools import check_vision_bundle as pair
from tools import replay_cycle_vision as replay


class PairTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.apk = root/"mobile.apk"
        self.pc = root/"portable"
        self.agent = self.pc/"agent/ma9-agent/ma9-agent.exe"
        self.agent.parent.mkdir(parents=True)
        self.agent.write_bytes(b"example archive")
        self.cases = root/"cases.json"
        self.cases.write_bytes(b'[{"kind":"choice","expected":[true]}]')
        self.models = ("det.onnx","rec.onnx","keys.txt","english_v4/rec.onnx","english_v4/keys.txt")
        with ZipFile(self.apk,"x") as archive:
            for name in self.models:
                archive.writestr(pair.BUNDLE+"ocr/"+name, name.encode())
            archive.writestr(pair.BUNDLE+"ocr/unexpected.dat", b"must not be extracted")
        self.mobile = dict(apk=self.apk.name, desktop=self.pc.name, passed=True)
        self.desktop = dict(desktop=self.pc.name, passed=True)

    def test_pair_requires_full_racing_data_and_ascii_aliases(self):
        from tools.prepare_android_bundle import PHASE2_DATA_FILES
        root = self.pc.parent
        payloads = {}
        for src, dest in PHASE2_DATA_FILES:
            path = root/"data"/src
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(src.encode())
            payloads[pair.BUNDLE+"data/"+dest] = path.read_bytes()
        meta = dict(stage="phase2_full_data", data_files=len(payloads), data_bytes=sum(map(len,payloads.values())))
        def verify(data, metadata):
            with ZipFile(self.apk,"w") as z:
                for name, content in data.items():
                    z.writestr(name, content)
            with ZipFile(self.apk) as z:
                return pair.verify_racing_data(z, metadata, root)
        self.assertEqual(verify(payloads,meta)["data_files"],len(payloads))
        for field, value in (("stage","mvp_phase1_non_racing"),("data_files",1),("data_bytes",0)):
            with self.assertRaises(ValueError):
                verify(payloads,dict(meta,**{field:value}))
        bad = payloads.copy()
        alias = pair.BUNDLE+"data/sources/cn_max_rank_catalog.csv"
        bad[alias] = b"x"*len(bad[alias])
        with self.assertRaises(ValueError):
            verify(bad,meta)
        del bad[alias]
        with self.assertRaises(ValueError):
            verify(bad,meta)

    def test_full_data_tracks_optional_vehicle_nicknames(self):
        from tools import prepare_android_bundle as bundle

        root = self.pc.parent
        main = root / "main"
        (root / "agent/ma9_agent").mkdir(parents=True)
        for src, _ in bundle.phase2_data_files(root / "data"):
            path = root / "data" / src
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(src.encode())
        rel = "data/sources/vehicle_cn_nicknames.json"
        source = root / rel
        target = main / pair.BUNDLE / rel

        def stage(full_data=True):
            with patch.object(bundle, "REQUIRED_OCR_FILES", ()), patch.object(
                    bundle.runpy, "run_path", side_effect=[
                        dict(ENGLISH_OCR_PINS={}, verified_ocr_models=lambda _: {}),
                        dict(compile_rules=lambda _: dict(nodes=[], images=[]), FILENAME="rules.json"),
                        dict(contents=lambda _: {})]):
                return bundle.stage_android_bundle(root, main, full_data=full_data)

        def verify(meta):
            with ZipFile(self.apk, "w") as apk:
                for path in (main / pair.BUNDLE / "data").rglob("*"):
                    if path.is_file():
                        apk.write(path, path.relative_to(main).as_posix())
            with ZipFile(self.apk) as apk:
                pair.verify_racing_data(apk, meta, root)

        old = stage()
        verify(old)
        source.write_text('{"car": {"aliases": ["三菱"]}}', encoding="utf-8")
        with self.assertRaises(ValueError):
            verify(old)
        full = stage()
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertEqual(full["data_files"], old["data_files"] + 1)
        self.assertEqual(full["data_bytes"], old["data_bytes"] + source.stat().st_size)
        verify(full)
        stage(full_data=False)
        self.assertFalse(target.exists())
        stage()
        source.unlink()
        verify(stage())
        self.assertFalse(target.exists())

    def run_pair(self, replay_result):
        proc = SimpleNamespace(stdout=json.dumps(self.mobile).encode())
        with patch("subprocess.run", return_value=proc) as command, \
                patch.object(pair,"check_desktop",return_value=self.desktop), \
                patch.object(pair,"replay_packed", side_effect=replay_result):
            result = pair.check_pair(self.apk,self.pc,android_python="python-test",cases=self.cases)
        self.assertEqual(command.call_args.args[0][0], "python-test")
        self.assertTrue(command.call_args.kwargs["check"])
        return result

    def test_combined_pass_is_bound_to_both_binaries(self):
        report = self.run_pair(lambda *_:dict(passed=True))
        self.assertTrue(report["passed"])
        self.assertEqual(report["apk_sha256"],sha256(self.apk.read_bytes()).hexdigest())
        self.assertEqual(report["agent_sha256"],sha256(self.agent.read_bytes()).hexdigest())
        self.assertFalse(self.run_pair(lambda *_:dict(passed=False))["passed"])

    def test_wrong_interpreter_result_or_package_replacement_is_rejected(self):
        def replacement(*args):
            self.agent.write_bytes(b"different archive")
            return dict(passed=True)
        with self.assertRaisesRegex(ValueError, "变动"):
            self.run_pair(replacement)
        self.mobile["desktop"] = "other"
        with self.assertRaisesRegex(ValueError, "对应"):
            self.run_pair(lambda *_:self.fail("wrong pair must not start OCR"))
        self.mobile["desktop"] = self.pc.name
        self.desktop["passed"] = False
        with self.assertRaisesRegex(ValueError, "桌面"):
            self.run_pair(lambda *_:self.fail("desktop not verified"))

    def test_uses_only_the_models_in_the_approved_apk(self):
        folders = []
        def engines(resource, models):
            folders.append(models)
            self.assertEqual(resource,self.pc/"resource")
            self.assertEqual({p.relative_to(models).as_posix() for p in models.rglob("*") if p.is_file()},
                             set(self.models))
            for name in self.models:
                self.assertEqual((models/name).read_bytes(),name.encode())
            return object(),object()
        with patch.object(replay,"engines",side_effect=engines), \
                patch.object(replay,"compare",return_value=dict(passed=True)) as compare:
            result = pair.replay_packed(self.apk,self.pc,self.cases)
        self.assertEqual(result["cases_sha256"],sha256(self.cases.read_bytes()).hexdigest())
        self.assertEqual(compare.call_args.args[0],json.loads(self.cases.read_bytes()))
        self.assertEqual(len(folders),1)
        self.assertFalse(folders[0].exists())

    def test_modules_of_a_subpackage_are_compared_like_all_others(self):
        from importlib.util import MAGIC_NUMBER
        import marshal
        source = self.pc.parent/"ma9_agent"
        (source/"engine").mkdir(parents=True)
        (source/"engine/__pycache__").mkdir()
        (source/"engine/__pycache__/ignored.py").write_text("IGNORED = 1\n")
        files = {"__init__.py":"", "a.py":"A = 1\n", "engine/__init__.py":"", "engine/a.py":"A = 2\n"}
        for name, text in files.items():
            (source/name).write_text(text)

        def packed(changed=()):
            path = self.pc.parent/"app.imy"
            with ZipFile(path,"w") as archive:
                for name, text in {**files, **dict(changed)}.items():
                    if text is not None:
                        code = marshal.dumps(compile(text, name, "exec", dont_inherit=True, optimize=0))
                        archive.writestr("ma9_agent/"+name+"c", MAGIC_NUMBER+bytes(12)+code)
            with ZipFile(path) as archive:
                return pair.verify_modules(archive, source)

        self.assertEqual(packed(), 4)
        with self.assertRaisesRegex(ValueError, "增减"):
            packed({"engine/a.py":None})
        with self.assertRaisesRegex(ValueError, "不一致"):
            packed({"engine/a.py":"A = 3\n"})

    def test_coverage_manifest_tracks_subpackages_without_bypass_entry(self):
        from tools import build_baseline_package as builder
        out = self.pc.parent/"cov"
        out.mkdir()
        builder.write_coverage_manifest(out)
        manifest = json.loads((out/"global_garage_coverage_manifest.json").read_text("utf-8"))
        self.assertIn("agent/ma9_agent/engine/gateway.py", manifest["source_sha256"])
        self.assertIn("ma9_agent.engine.gateway", manifest["compiled_source_modules"])
        self.assertNotIn("agent/engine_main.py", manifest["source_sha256"])
        self.assertNotIn("engine_main", manifest["compiled_source_modules"])
