"""Exercise the gate on disposable repositories, without touching the user's index."""

from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import os
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import venv

from tools import codex_gate as gate


class Repository(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "ticket repo"
        self.repo.mkdir()
        env = patch.dict(os.environ, OWNED_FILES="")
        env.start()
        self.addCleanup(env.stop)
        self.git("init", "-q")
        self.write(".gitignore", "*.ignored\n")
        self.write("agent/a.py", "first\nsecond\nthird\n")
        self.commit()

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Gate", "-c", "user.email=test@example.org",
                        "-c", "commit.gpgsign=false", *args], cwd=self.repo, check=True, capture_output=True)

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")

    def check(self, *args, error=None):
        log = StringIO()
        with redirect_stdout(log), redirect_stderr(log):
            code = gate.main(["--repo", str(self.repo), *args])
        self.assertEqual(code, int(error is not None), log.getvalue())
        if error:
            self.assertIn(error, log.getvalue())
        return log.getvalue()

    def gate(self, *args, error=None):
        return self.check("--owned-files", "**", *args, error=error)


class Ownership(Repository):
    def test_required_options_and_empty(self):
        self.check("--allow-empty", error="OWNED_FILES")
        self.write("cache.ignored", "noise")
        self.gate(error="empty")
        self.gate("--allow-empty")
        self.gate("--base-ref", "absent", error="gate failed")

    def test_union_including_index_only_and_unicode(self):
        self.write("agent/a.py", "changed\n")
        self.git("add", "agent/a.py")
        self.write("agent/a.py", "first\nsecond\nthird\n")
        self.write(".gitignore", "*.ignored\n*.bak\n")
        self.write("工具/子目录/两个 字.py", "pass")
        output = self.check("--owned-files", "工具/*.py", error="outside")
        for name in ("agent/a.py", ".gitignore", "工具/子目录/两个 字.py"):
            self.assertIn(name, output)
        os.environ["OWNED_FILES"] = r"agent\*.py,工具/**/*.py; .gitignore"
        self.check()
        self.check("--owned-files", "agent/*", error=".gitignore")

    def test_rename_locks_both_paths(self):
        self.git("mv", "agent/a.py", "other.py")
        self.check("--owned-files", "other.py", error="agent/a.py")
        self.check("--owned-files", "agent/a.py", error="other.py")
        self.gate("--max-net-added", "0")

    def test_empty_new_file_and_net_deletion(self):
        self.write("empty.py", "")
        self.gate("--max-net-added", "0")
        self.git("rm", "-q", "agent/a.py")
        self.gate("--max-net-added", "-3")
        self.gate("--max-net-added", "-4", error="net added -3")

    def test_receipt_argument(self):
        path = self.root / "receipt.txt"
        self.gate("--allow-empty", "--receipt", str(path), error="receipt.txt")
        path.write_text("abc1234 | 缺门禁 | tools/a.py +1 | 未触发 | 3 | 无", encoding="utf-8")
        self.gate("--allow-empty", "--receipt", str(path))

    def test_net_counts_deletions_index_untracked_and_post_commit(self):
        self.write("agent/a.py", "first\n")
        self.write("staged.txt", "new\n")
        self.git("add", "staged.txt")
        self.write("new.txt", "+++\n---\nlast")
        self.write("empty", "")
        self.write("binary.bin", "\0\n\n")
        self.gate("--max-net-added", "1", error="net added 2")
        self.gate("--max-net-added", "2")
        self.commit()
        self.gate(error="empty")
        self.gate("--base-ref", "HEAD~1", "--max-net-added", "2")
        self.gate("--base-ref", "HEAD~1", "--max-net-added", "1", error="net added 2")


class Architecture(Repository):
    manifest = "android/app/src/main/AndroidManifest.xml"

    def xml(self, body):
        return ('<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
                + body + '</manifest>')

    def test_head_runtime_sources(self):
        root = Path(gate.__file__).resolve().parents[1]
        paths = gate.git(root, "ls-tree", "-rz", "--name-only", "HEAD", "--", "agent/ma9_agent", "android")
        targets = [p for p in paths.decode().split("\0") if p and gate.architecture_target(p)]
        self.assertIn(self.manifest, targets)
        self.assertIn("android/app/build.gradle.kts", targets)
        self.assertIn("agent/ma9_agent/screen_risk.py", targets)
        # Read only the selected HEAD blobs, independent of local edits.
        request = "".join(f"HEAD:{p}\n" for p in targets).encode()
        blobs = BytesIO(subprocess.check_output(["git", "cat-file", "--batch"], cwd=root, input=request))
        for path in targets:
            size = int(blobs.readline().split()[2])
            gate.check_architecture(path, blobs.read(size).decode("utf-8-sig"))
            self.assertEqual(blobs.read(1), b"\n")

    def test_runtime_bans(self):
        for code, reason in (
            ('["su", "-c", "mkfifo /data/local/tmp/control"]', "daemon FIFO"),
            ('"app_process"\n"mkfifo /data/local/tmp/pipe"', "daemon FIFO"),
            ('"screencap /data/local/tmp/frame.png"\n"chmod 666 /data/local/tmp/frame.png"', "screenshot"),
            ('os.chmod("/data/local/tmp/capture.raw", 0o666)', "screenshot"),
            ('"chmod 0666 /data/local/tmp/frame.jpg"', "screenshot"),
            ('open("/dev/input/event2", "wb")', "raw input"),
            ('FileOutputStream("/dev/input/event0")', "raw input"),
            ('node = "/dev/input/event3"\nos.open(node, mode)', "raw input"),
            ('Path("/dev/input/event4").write_bytes(data)', "raw input"),
            ('"echo data > /dev/input/event1"', "raw input"),
            ('"wm size 1080x2400"', "wm size"),
            ('listOf("wm", "size", "reset")', "wm size"),
            ('listOf("wm", "size", resolution)', "wm size"),
        ):
            with self.subTest(code=code):
                path = "android/src/main/A.kt" if code.startswith(("File", "listOf")) else "agent/ma9_agent/a.py"
                target = self.write(path, code)
                self.gate(error=reason)
                target.unlink()

    def test_gradle_variants(self):
        for ext, flavors in (("", "root {} nonRoot {}"), (".kts", 'create("root")\ncreate("noRoot")')):
            with self.subTest(ext=ext):
                path = "android/app/build.gradle" + ext
                self.write(path, "android { productFlavors { " + flavors + " } }")
                self.gate(error="productFlavors")
                self.write(path, "android { productFlavors { demo {} full {} } }")
        self.gate()

    def test_manifest_components(self):
        self.write(self.manifest, self.xml('<uses-permission android:name="android.permission.KILL_BACKGROUND_PROCESSES"/>'))
        self.gate(error="KILL_BACKGROUND_PROCESSES")
        for tag in ("receiver", "service"):
            with self.subTest(tag=tag):
                component = f'<{tag} android:exported="true"\n android:name=".Control" />'
                protected = '<service android:exported="true" android:permission="app.INTERNAL"/>'
                self.write(self.manifest, self.xml("<application>" + protected + component + "</application>"))
                self.gate(error="unprotected exported " + tag)

    def test_staged_manifest_cannot_be_hidden(self):
        self.write(self.manifest, self.xml('<receiver android:exported="true" android:permission=""/>'))
        self.git("add", self.manifest)
        self.write(self.manifest, self.xml('<receiver android:exported="false"/>'))
        self.gate(error="unprotected exported receiver")

    def test_manifest_permission_deleted(self):
        component = '<receiver android:exported="true"\n{} android:name=".Control"/>'
        self.write(self.manifest, self.xml(component.format(' android:permission="app.INTERNAL"\n')))
        self.gate()
        self.commit()
        self.write(self.manifest, self.xml(component.format("")))
        self.gate(error="unprotected exported receiver")

    def test_legal_commands_entries_and_fixtures(self):
        for path in ("tools/lint.py", "agent/tests/a.py", "agent/ma9_agent/fixtures/a.py",
                     "android/app/src/androidTest/Test.kt", "android/app/src/test/A.kt"):
            self.write(path, '"wm size reset"')
        self.write("agent/ma9_agent/a.py", '# wm size reset\nquery = "wm size"\npath = "/dev/input/event0"\n'
                   'log = open("diagnostics.txt")\nread_size = ["wm", "size"]')
        self.write("android/app/src/test/AndroidManifest.xml", self.xml('<receiver android:exported="true"/>'))
        self.write("android/app/Main.kt", '// wm size 720x1280\nval cmd = "su -c id"\n'
                   'val file = "chmod 600 /data/local/tmp/screenshot.png"')
        self.write(self.manifest, self.xml('<application><receiver android:exported="false"/>'
                   '<service android:exported="true"><intent-filter>'
                   '<action android:name="android.accessibilityservice.AccessibilityService"/>'
                   '</intent-filter></service></application>'))
        self.gate()


class StaticScan(Repository):
    def test_fixed_chinese_copy_slices(self):
        self.write("agent/a.py", "CAPTION = '试驾赛事'\n")
        self.commit()
        for expr in ("_TRIAL_INTRO[:-1]", "CAPTION[: -2]", "'试驾赛事'[:-1]"):
            with self.subTest(expr=expr):
                self.write("agent/a.py", f"CAPTION = '试驾赛事'\nmatched = text == {expr}\n")
                self.gate(error="fixed Chinese copy slice")

    def test_exact_screen_word_count(self):
        for code in ("ok = len(words) == len(rows)", "ok = (len(matched_rows)\n == len(obs.evidence.words))",
                     "def check():\n    if len(words) != len(rows) or unsafe:\n        return None"):
            with self.subTest(code=code):
                self.write("agent/new.py", code)
                self.gate(error="exact screen word count")

    def test_only_length_operator_changed(self):
        code = "ok = (len(risk_words)\n      <= len(rows))\n"
        self.write("agent/a.py", code)
        self.commit()
        self.write("agent/a.py", code.replace("<=", "=="))
        self.gate(error="exact screen word count")

    def test_whitelist_rules_ignore_old_lines_tests_and_normal_operations(self):
        old = "prefix = _TRIAL_INTRO[:-1]\nok = len(words) == len(rows)\n"
        self.write("agent/a.py", old)
        self.commit()
        self.write("agent/a.py", old + "TEXT = 'abc'\nDATA = (1, 2, 3)\n"
                   "items = rows[:-1], DATA[:-2], TEXT[:-1], _TRIAL_INTRO[-1], _TRIAL_INTRO[:-3]\n"
                   "ok = len(words) <= len(rows) and len(items) == len(rows)\n"
                   "aligned = len(local_words) == len(local_rows)\n"
                   "different = len(words) != len(rows)\n# _TRIAL_INTRO[:-2]\n"
                   "example = 'len(words) == len(rows)'\n")
        self.write("agent/tests/example.py", old)
        self.write("agent/test_example.py", old)
        self.gate()

    def test_image_hashes(self):
        for code in ("hashlib.sha256(frame.tobytes())", "md5(pixels)", "hashlib.new('md5', img)"):
            with self.subTest(code=code):
                self.write("agent/a.py", code)
                self.gate(error="image hash")
        self.write("agent/a.py", "sha256(config.read_bytes())")
        self.gate()
        self.write("android/app/src/main/Scan.kt", 'MessageDigest.getInstance("SHA-256").digest(bitmap)')
        self.gate(error="image hash")

    def test_hash_argument_changed_without_touching_call_line(self):
        self.write("agent/a.py", "checksum = hashlib.sha256(\n    config.read_bytes()\n)\n")
        self.commit()
        self.write("agent/a.py", "checksum = hashlib.sha256(\n    pixels\n)\n")
        self.gate(error="image hash")

    def test_unrelated_checksums_and_documentation(self):
        self.write("agent/a.py", "digest = md5(config)\nframe = read()\n# size == (1606, 720)\n")
        self.write("android/src/main/Settings.kt", 'MessageDigest.getInstance("MD5").digest(settings)')
        self.gate()

    def test_pixels_and_resolution(self):
        for code in ("img.crop((100, 20, 310, 72))", "roi = (1,\n 100, 3, 200)",
                     "box = (x, 1_200, 300, y)"):
            with self.subTest(code=code):
                self.write("agent/new.py", code)
                self.gate(error="pixel box")
        for code in ("width == 1606", "720 == height", "frame.shape[1] == 1606", "size == (1606, 720)"):
            with self.subTest(code=code):
                self.write("agent/new.py", code)
                self.gate(error="fixed resolution")

    def test_only_changed_expressions_and_business_paths(self):
        self.write("agent/a.py", "roi = (100, 200, 300, 400)\n")
        self.commit()
        self.write("agent/a.py", "roi = (100, 200, 300, 400)\nratio = (0.1, 0.2, 0.4, 0.8)\n")
        for path in ("agent/tests/a.py", "agent/test_demo.py", "android/app/src/test/T.kt",
                     "android/app/src/androidTest/T.kt", "tools/sample.py"):
            self.write(path, "sha256(image)\nwidth == 1606\nallow_purchase = True")
        self.write("android/src/main/A.kt", "width == 1606")
        self.gate()

    def test_retired_symbols_even_in_tools_or_tests(self):
        for symbol in ("is_modal_" "top_bar_dimmed", "_reuse_" "static", "Observer._reuse_" "static"):
            with self.subTest(symbol=symbol):
                self.write("tools/tests/example.py", symbol + "()")
                self.gate(error="retired symbol")

    def test_deleting_retired_code_is_allowed(self):
        self.write("tools/old.py", "Observer._reuse_" "static()\n")
        self.commit()
        self.write("tools/old.py", "pass")
        self.gate()

    def test_cannot_hide_staged_violation(self):
        self.write("agent/a.py", "md5(frame)")
        self.git("add", "agent/a.py")
        self.write("agent/a.py", "first\nsecond\nthird\n")
        self.gate(error="image hash")
        self.git("checkout", "--", "agent/a.py")
        self.commit()
        self.gate("--base-ref", "HEAD~1", error="image hash")

    def test_remove_each_guard_independently(self):
        checks = ["StartLedger()", "rating_guard(event)", "spend_guard()", "ticket_cost(frame)",
                  "is_forbidden_purchase_visual(frame)", "block_modal_purchase()", "stop_on_spend"]
        self.write("agent/a.py", "\n".join(checks))
        self.commit()
        for check in checks:
            with self.subTest(check=check):
                self.write("agent/a.py", "\n".join(c for c in checks if c != check))
                self.gate(error="removed guard")
        self.write("agent/a.py", "\n".join("result = " + c for c in reversed(checks)))
        self.gate()

    def test_guard_must_remain_active_in_same_file(self):
        self.write("agent/a.py", "from ledger import StartLedger\nledger = StartLedger()\n")
        self.commit()
        self.write("agent/a.py", "from ledger import StartLedger\n# StartLedger()\n")
        self.write("agent/b.py", "ledger = StartLedger()")
        self.gate(error="removed guard")
        self.write("agent/a.py", 'log("StartLedger()")\nledger: StartLedger\n')
        self.gate(error="removed guard")

    def test_deleted_android_guard_file(self):
        path = self.write("android/src/main/Safety.kt", "if (purchaseGuard()) return")
        self.commit()
        path.unlink()
        self.gate(error="removed guard")

    def test_index_guard_cannot_be_restored_just_in_worktree(self):
        self.write("agent/a.py", "rating_guard(event)\n")
        self.commit()
        self.write("agent/a.py", "pass\n")
        self.git("add", "agent/a.py")
        self.write("agent/a.py", "rating_guard(event)\n")
        self.gate(error="removed guard")

    def test_bypass_flags(self):
        for code in ("rating_guard = False", "ENABLE_START_LEDGER = 0", "stop_on_spend: bool = False",
                     "allow_purchase=True", "skip_ticket_price_check = 1", 'cfg["modal_guard"] = False',
                     "val bypassSpendGuard = true", "val purchaseGuardEnabled = false"):
            with self.subTest(code=code):
                self.write("android/main/A.kt" if code.startswith("val") else "agent/a.py", code)
                self.gate(error="guard bypass")
                self.write("agent/a.py", "rating_guard = True\nallow_purchase = False")
        self.write("android/main/A.kt", "val bypassSpendGuard = false")
        self.gate()


class Replay(Repository):
    def interpreter(self, name):
        directory = self.root / name
        venv.EnvBuilder(with_pip=False).create(directory)
        return str(directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))

    def command(self, python, code):
        args = [python, "-c", code]
        return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)

    def test_all_automatic_paths(self):
        for path in ("screen_evidence.py", "screen_risk.py", "viewport.py", "engine/evidence.py",
                     "engine/observer.py", "engine/menu_evidence.py", "engine/page_rois.py",
                     "deep/vision/picker.py", "ocr_pipeline.py", "engine/foo_vision.py"):
            with self.subTest(path=path):
                target = self.write("agent/ma9_agent/" + path, "pass")
                self.gate(error="--onnx-cmd required")
                target.unlink()
        self.write("tools/vision.py", "pass")
        self.gate()
        self.gate("--require-onnx", error="--onnx-cmd required")

    def test_invalid_interpreter_even_if_output_mentions_onnxruntime(self):
        self.write("agent/ma9_agent/viewport.py", "pass")
        self.gate("--onnx-cmd", "echo onnxruntime", error="must invoke Python")
        os.environ.pop("PYTHONPATH", None)
        cmd = self.command(self.interpreter("isolated"), "print('onnxruntime')")
        self.gate("--onnx-cmd", cmd, error="requires importable onnxruntime")

    def test_real_subprocess_contract(self):
        # A disposable environment tests command execution, not model accuracy.
        python = self.interpreter("replay")
        os.environ["PYTHONPATH"] = str(self.write("deps/onnxruntime.py", "# import probe fixture").parent)
        self.write("assets/resource/model/ocr/fixture", "")
        self.write("agent/ma9_agent/engine/observer.py", "pass")
        code = ("import os, onnxruntime; "
                "assert os.environ['MA9_OCR_MODELS']==os.path.abspath('assets/resource/model/ocr'); "
                "assert os.path.exists('agent/a.py'); print('10 passed')")
        self.assertIn("10 passed", self.gate("--onnx-cmd", self.command(python, code)))
        for code in ("pass", "print('   ')", "print('OK'); exit(3)", "print('SKIPPED')",
                     "print('3 passed, 1 skipped')", "print('0 passed')", "print('Ran 0 tests')",
                     "import sys; print('OK'); print('skipped=1', file=sys.stderr)"):
            with self.subTest(code=code):
                self.gate("--onnx-cmd", self.command(python, code), error="ONNX failed")
        self.commit()
        self.gate("--allow-empty", "--require-onnx", "--onnx-cmd", self.command(python, "print('OK')"))
        self.gate("--base-ref", "HEAD~1", error="--onnx-cmd required")


class Receipt(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "receipt.txt"
        self.values = ["abcdef1", "漏检新增文件", "tools/a.py +5/-2", "未触发（工具）", "12", "无"]

    def test_valid_formats(self):
        self.path.write_text(" | ".join(self.values), encoding="utf-8")
        gate.receipt(self.path)
        lines = [f"{k}：{v}" for k, v in zip(gate.FIELDS, self.values)]
        self.path.write_text(" | ".join(lines), encoding="utf-8")
        gate.receipt(self.path)
        self.path.write_text("\n\n" + "\n".join(reversed(lines)), encoding="utf-8-sig")
        gate.receipt(self.path)
        for prefix in ("\n\n\n", "Commit SHA: abcdef1\n"):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                self.path.write_text(prefix + "\n".join(lines), encoding="utf-8")
                gate.receipt(self.path)

    def test_missing_encoding_size_and_structure(self):
        with self.assertRaises(OSError):
            gate.receipt(self.path)
        for data in (b"", b"\xff", b"   ", b"\n"*9, b"a|b|c", b"unknown: test\n", b"Commit SHA: abcdef1\n"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.path.write_bytes(data)
                gate.receipt(self.path)

    def test_empty_placeholder_or_invalid_fields(self):
        for i, bad in enumerate(("xyz", " ", "a.py", "N/A", "passed", "待填写")):
            with self.subTest(index=i), self.assertRaises(ValueError):
                values = self.values.copy()
                values[i] = bad
                self.path.write_text("|".join(values), encoding="utf-8")
                gate.receipt(self.path)
