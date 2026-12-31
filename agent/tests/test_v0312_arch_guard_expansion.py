"""Regression cases for engine crop detection and the legacy size ratchet."""
import pytest

import test_architecture_guard as guard


@pytest.mark.parametrize("base", [
    "frame", "img", "bgr", "crop", "screen", "image", "raw_frame", "canvas",
    "obs.frame", "state.screen", "self._image", "obs.frame.copy()", "frame[:, :, 0]",
])
def test_frame_names_and_views(base):
    assert guard._raw_page_crops(f"{base}[33:34, x0:x1, 2]") == [1]


@pytest.mark.parametrize("axes", [
    "65:", ":65", "0:65, :", "0:1, 32:100", "y:120, x:x+w", "100:end, 0",
    ":-65, :", "-60:-35, :", "1, 40:64", ":, +90:, :3",
])
def test_fixed_bounds_on_either_spatial_axis(axes):
    assert guard._raw_page_crops(f"frame[{axes}]") == [1]


@pytest.mark.parametrize("axes", [
    ":16, :16", "0:32, -32:", "32:64, :64", "::100, ::200", ":, :, 100:300",
    "h*100:h*300, x:x+200", "layout.top:layout.bottom, :",
])
def test_feature_grids_strides_channels_and_computed_bounds(axes):
    assert guard._raw_page_crops(f"frame[{axes}]") == []


def test_aliases_are_ordered_and_local():
    source = """\
def first(obs):
    a = b = obs.raw_frame
    buf: Array = a
    buf[80:120, :] = 0
    b[:100]
    buf = records
    buf[:100]
    def inner(b):
        return b[:100]
    return b[:100]

async def second(b):
    return b[:100]
"""
    assert guard._raw_page_crops(source) == [4, 5, 10]


def test_alias_from_one_branch_survives_the_join():
    source = "if ready:\n    buf = frame\nelse:\n    buf = other\nbuf[:, 80:]"
    assert guard._raw_page_crops(source) == [5]


def test_unknown_matrix_is_reported_for_review_without_assuming_its_type():
    source = "buf = transform(frame)\nbuf[80:120, x:x+w, 2]"
    with pytest.warns(UserWarning, match="nav/helper.py:2: .*buf"):
        assert guard._raw_page_crops(source, filename="nav/helper.py") == []


def test_guard_reports_nested_non_page_module(tmp_path, monkeypatch):
    path = tmp_path / "nav" / "nested" / "helper.py"
    path.parent.mkdir(parents=True)
    path.write_text("buf = obs.frame\nbuf[70:, :]\n", encoding="utf-8")
    monkeypatch.setattr(guard, "ENGINE_DIR", tmp_path)
    with pytest.raises(AssertionError, match="nav/nested/helper.py:2"):
        guard.ArchitectureGuardTests().test_page_crops_use_resolution_aware_bounds()


def test_no_new_caps_or_rebound_even_when_another_dimension_shrinks():
    old = {"a": 610, "b": (700, 3)}
    assert not guard._cap_increases(old, {"b": (690, 3)})
    assert guard._cap_increases(old, {"a": 611})
    assert guard._cap_increases(old, {"b": (701, 2)})
    assert guard._cap_increases(old, {"b": (699, 4)})
    assert guard._cap_increases(old, {"c": 601})


def test_headroom_reports_both_tables_and_removable_exemptions(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(guard, "LEGACY_FILE_LINE_CAPS", {"a.py": 650, "b.py": 601})
    monkeypatch.setattr(guard, "LEGACY_GOD_LINE_AND_SYMBOL_CAPS", {"a.py": (650, 2)})
    (tmp_path / "a.py").write_text("pass\n" * 618, encoding="utf-8")
    (tmp_path / "b.py").write_text("pass\n" * 600, encoding="utf-8")
    tighten, remove = guard.legacy_cap_headroom(32)
    assert "650 -> 618" in tighten and "LEGACY_GOD_LINE_AND_SYMBOL_CAPS" in tighten
    assert "remove line exemption" in remove
    assert guard.legacy_cap_headroom(33) == [remove]


def test_loot_shield_crop_has_no_review_only_escape():
    src = "buf = transform(frame)\nbuf[83:124, x-pad:x+pad, 2]"
    assert guard._raw_page_crops(src, filename="loot_pages.py") == [2]
