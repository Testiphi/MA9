import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tools.pull_android_cycle import collect, reader, write_new


class CyclePullTests(TestCase):
    def setUp(self):
        self.sid = "20261222-011000-abcd1234"
        self.base = "basic_cycle/" + self.sid
        self.trial = "20261222-011023-a0ab1111"
        self.loot = "android-20261222-011110-901234"
        self.second = "android-20261222-011120-901235"
        self.f = {
            "basic_cycle": b"20261222-012000-ffffffff\nchecked.json\n",
            self.base+"/summary.json": self.encode(session=self.sid, state="completed",kind="regular"),
            self.base+"/events.jsonl": b"".join([
                self.encode(event="accepted",key="trial",session=self.trial,skipped=False),
                self.encode(event="accepted",key="daily_loot",session=self.loot,skipped=False),
                self.encode(event="end")]),
            "android_runs/20261222-011033-000000_multiplayer.json":
                self.encode(task_id="multiplayer",report=dict(session="unrelated")),
            "android_runs/20261222-011055-000001_multiplayer.json":
                self.encode(task_id="multiplayer",report=dict(session=self.trial)),
            "android_runs/20261222-011150-123456_daily_loot.json":
                self.encode(task_id="daily_loot",report=dict(sessions=[self.loot,self.second])),
            "mp_trial/sessions/"+self.trial+"/rounds.jsonl": b"{}\n",
            "mp_trial/sessions/"+self.trial+"/summary.json": b"{}",
            "daily_loot/"+self.loot+"/events.jsonl": b"{}\n",
            "daily_loot/"+self.second+"/events.jsonl": b"{}\n",
        }

    @staticmethod
    def encode(**data):
        return json.dumps(data).encode()+b"\n"

    def read(self,path,*,listing=False):
        if path == "android_runs" and listing:
            names = [f.split("/")[-1] for f in self.f if f.startswith("android_runs/")]
            names += ["20261222-012020-100000_daily_loot.json","20261222-011110-100000_daily_loot.json;arg"]
            return "\n".join(names).encode()
        return self.f[path]

    def test_exact_sessions_only_and_no_overwrite(self):
        data = collect(self.read,self.sid)
        self.assertEqual(len(data),8)
        self.assertFalse(any(b"unrelated" in v for v in data.values()))
        with TemporaryDirectory() as d:
            out = Path(d)/"proof"
            write_new(out,data)
            self.assertEqual(set(json.loads((out/"manifest.json").read_bytes())),set(data))
            with self.assertRaises(FileExistsError):
                write_new(out,data)

    def test_rejects_paths_before_reading_and_ambiguous_reports(self):
        for bad in ("../",self.sid+";ls",self.sid+"/../config"):
            with self.assertRaises(ValueError):
                collect(self.read,bad)
        self.f["android_runs/20261222-011056-000002_multiplayer.json"] = self.encode(
            task_id="multiplayer", report=dict(session=self.trial))
        with self.assertRaisesRegex(ValueError,"重复"):
            collect(self.read,self.sid)
        del self.f["android_runs/20261222-011056-000002_multiplayer.json"]
        self.f["android_runs/20261222-011150-123456_daily_loot.json"] = self.encode(
            task_id="daily_loot",report=dict(sessions=[self.loot,"../../other"]))
        with self.assertRaises(ValueError):
            collect(self.read,self.sid)

    def test_running_or_changed_cycle_is_not_a_snapshot(self):
        calls = 0
        def changed(path, **kw):
            nonlocal calls
            if path.endswith("summary.json") and path.startswith("basic_cycle/"):
                calls += 1
                if calls > 1:
                    return b"{}"
            return self.read(path,**kw)
        with self.assertRaisesRegex(ValueError,"变化"):
            collect(changed,self.sid)
        self.f[self.base+"/summary.json"] = self.encode(session=self.sid,state="running")
        with self.assertRaisesRegex(ValueError,"运行"):
            collect(self.read,self.sid)

    def test_device_commands_use_only_run_as_list_and_read(self):
        with patch("tools.pull_android_cycle.subprocess.check_output") as run:
            data = reader(Path("adb"), "tablet")
            data("basic_cycle",listing=True)
            data(self.base+"/summary.json")
        for call, expected in zip(run.call_args_list, (["ls","-1"],["cat"])):
            self.assertEqual(call.args[0][:-1],
                             ["adb","-s","tablet","exec-out","run-as","com.ma9.host.debug"]+expected)
