"""Pure-data `live_events.json` rotation, whitelist, sandbox, and override tests (P1-1)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from ma9_agent.engine.condition_rotation import ConditionRotation, event_title
from ma9_agent.engine.live_events import (
    DEFAULT_LIVE_EVENTS,
    LIVE_EVENTS_REL,
    load_live_events,
    parse_live_events,
)
from ma9_agent.engine.resource_pack import (
    ResourceResolver,
    build_override_pack,
    install_override_pack,
    override_status,
    validate_resource_payload,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class LiveEventsPackTests(unittest.TestCase):
    def test_builtin_live_events_file_is_valid_and_matches_defaults(self):
        path = REPO_ROOT / LIVE_EVENTS_REL
        raw = path.read_bytes()
        validate_resource_payload(LIVE_EVENTS_REL, raw)
        parsed = parse_live_events(json.loads(raw.decode("utf-8")))
        self.assertEqual(parsed, DEFAULT_LIVE_EVENTS)
        self.assertEqual(
            event_title("LEGO Technic Bugatti Chiron Pur Sport: 试驾赛事", parsed),
            "LEGOTECHNICBUGATTICHIRONPURSPORT:试驾赛事",
        )
        self.assertEqual(event_title("LEGO Technic Bugatti Chiron Pur Sport: 巅峰赛", parsed), "")
        self.assertEqual(event_title("LEGO Technic Bugatti", parsed), "")

    def test_schema_rejects_script_spend_ranked_relaxation_and_unknown_keys(self):
        base = json.loads((REPO_ROOT / LIVE_EVENTS_REL).read_text(encoding="utf-8"))

        bad_docs = [
            # Script / code / regex / spend keys at top-level or event-level
            {**base, "script": "print(1)"},
            {**base, "regex": ".*"},
            {**base, "condition_events": [{**base["condition_events"][0], "ticket_cost": 0}]},
            {**base, "condition_events": [{**base["condition_events"][0], "eval": "1+1"}]},
            # Removing mandatory ranked exclusion token
            {**base, "excluded_title_tokens": ["寻车", "暴动", "排名赛", "专属排名"]},
            # Sneaking a ranked token into identity or condition_keywords
            {**base, "condition_events": [{**base["condition_events"][0], "identity": "FOO:巅峰赛"}]},
            {**base, "condition_keywords": ["试驾赛事", "排名赛"]},
            # Duplicate id / non-bool enabled
            {**base, "condition_events": [base["condition_events"][0], base["condition_events"][0]]},
            {**base, "condition_events": [{**base["condition_events"][0], "enabled": "yes"}]},
        ]
        for idx, doc in enumerate(bad_docs):
            with self.subTest(case=idx):
                raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
                with self.assertRaises(ValueError):
                    validate_resource_payload(LIVE_EVENTS_REL, raw)

    def test_hot_override_rotates_condition_events_and_falls_back_on_tamper(self):
        custom_doc = {
            "schema_version": 1,
            "updated_at": "2027-01-05",
            "condition_events": [
                {
                    "id": "valkyrie_trial",
                    "identity": "ASTONMARTINVALKYRIE:试驾赛事",
                    "prefix": "ASTONMARTINVALKYRIE",
                    "require_token": "VALKYRIE",
                    "suffix": "试驾赛事",
                    "pair_group": "valkyrie_pair",
                    "direct_prescribed_car": "Aston Martin Valkyrie",
                    "enabled": True,
                },
                {
                    "id": "valkyrie_debut",
                    "identity": "ASTONMARTINVALKYRIE:惊艳亮相",
                    "prefix": "ASTONMARTINVALKYRIE",
                    "require_token": "VALKYRIE",
                    "suffix": "惊艳亮相",
                    "pair_group": "valkyrie_pair",
                    "direct_prescribed_car": None,
                    "enabled": True,
                },
            ],
            "condition_keywords": ["试驾赛事", "惊艳亮相", "条件赛", "新春巡礼"],
            "excluded_title_tokens": ["巅峰赛", "寻车", "暴动", "排名赛", "专属排名"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pack_path = tmp_path / "season.ma9p"
            build_override_pack(
                {LIVE_EVENTS_REL: json.dumps(custom_doc, ensure_ascii=False).encode("utf-8")},
                pack_path,
                pack_version="2027.01.05-r1",
            )
            data_root = tmp_path / "data_root"
            status = install_override_pack(pack_path, data_root)
            self.assertTrue(status["active"] and status["valid"])
            self.assertEqual(status["pack_version"], "2027.01.05-r1")

            resolved = ResourceResolver(REPO_ROOT, data_root).resolve_resource(LIVE_EVENTS_REL)
            self.assertTrue(resolved.resolve().is_relative_to((data_root / "overrides").resolve()))

            loaded = load_live_events(REPO_ROOT, data_root)
            self.assertEqual(loaded.tag("ASTONMARTINVALKYRIE:试驾赛事"), "valkyrie_trial")
            self.assertEqual(loaded.direct_prescribed_car("ASTONMARTINVALKYRIE:试驾赛事"), "Aston Martin Valkyrie")
            self.assertEqual(event_title("Aston Martin Valkyrie: 试驾赛事", loaded), "ASTONMARTINVALKYRIE:试驾赛事")
            self.assertEqual(event_title("Aston Martin Valkyrie: 巅峰赛", loaded), "")
            self.assertEqual(event_title("Aston Martin Valkyrie", loaded), "")

            rot = ConditionRotation(set(), set(), rules=loaded)
            memo = SimpleNamespace(event_identity="ASTONMARTINVALKYRIE:试驾赛事", plan=None)
            outcome = SimpleNamespace(kind="finished", result="round", facts={})
            rot.record(memo, outcome)
            self.assertEqual(rot.parked, "ASTONMARTINVALKYRIE:试驾赛事")
            self.assertTrue(rot.prefer_neighbour)

            # Tampering the installed override file must fail closed and fall back to built-in rules.
            override_file = data_root / "overrides" / LIVE_EVENTS_REL
            override_file.write_text('{"schema_version": 1, "script": "bad"}', encoding="utf-8")
            self.assertFalse(override_status(data_root)["active"])
            fell_back = load_live_events(REPO_ROOT, data_root)
            self.assertEqual(fell_back, DEFAULT_LIVE_EVENTS)


if __name__ == "__main__":
    unittest.main()
