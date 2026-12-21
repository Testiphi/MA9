"""No devices: compound template branches, required controls and report binding."""
from types import SimpleNamespace
from unittest import TestCase

from tools import replay_vision_nodes as replay


def leaf(*keys):
    return dict(recognition="TemplateMatch", template=list(keys))


class UnobservedRuleTests(TestCase):
    def test_each_branch_preserves_every_required_control(self):
        rule = dict(recognition="And", all_of=[
            leaf("first", "second"),
            dict(recognition="Or", any_of=[leaf("off"),
                dict(recognition="And", all_of=[leaf("zero"), leaf("skip")])]),
        ])
        alternatives = [[x["template"][0] for x in branch] for branch in replay.template_branches(rule)]
        self.assertEqual(alternatives, [["first","off"], ["first","zero","skip"],
                                        ["second","off"], ["second","zero","skip"]])
        self.assertEqual(rule["all_of"][0]["template"], ["first", "second"])

    def test_non_template_evidence_never_becomes_an_empty_pass(self):
        for kind in ("OCR", "ColorMatch"):
            with self.assertRaisesRegex(ValueError, "不能用模板合成"):
                list(replay.template_branches(dict(recognition=kind)))

    def test_unseen_report_only_tracks_missing_visual_nodes_of_same_build(self):
        engine = SimpleNamespace(rules=dict(nodes={"one": leaf("on"), "two": leaf("off"),
                                                   "same": leaf("off"), "text": dict(recognition="OCR")}))
        good = dict(vision_sha256=replay.rules_hash(engine.rules), frames=2, changed=[], named_hits={"one":1})
        self.assertEqual(replay.missing_groups(engine, good), [["two", "same"]])
        for bad in (dict(vision_sha256="old"), dict(changed=["one"]), dict(frames=0), dict(named_hits={})):
            with self.assertRaisesRegex(ValueError, "原图对照"):
                replay.missing_groups(engine, {**good, **bad})
        engine.rules["nodes"]["one"]["template"] = ["new"]
        with self.assertRaisesRegex(ValueError, "原图对照"):
            replay.missing_groups(engine, good)
