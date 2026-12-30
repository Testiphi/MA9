"""Local synthetic thumbnails and the verified reward reader. No image fixtures."""
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from ma9_agent import car_thumb_cache as cache, mp_dynamic_reward as dynamic
from ma9_agent.device_port import StoragePaths
from ma9_agent.engine.dynamic_reward_picker import claim_dynamic_reward
from ma9_agent.mp_dynamic_reward import cache_visible_rewards
from ma9_agent.mp_reward_options import CatalogPicker
from ma9_agent.mp_reward_strip import Card, Strip
from ma9_agent.viewport import bind_capture
from test_dynamic_reward_pipeline import BMW, NISSAN, ROOT, page


@pytest.fixture
def frame():
    texture = np.random.default_rng(8).integers(0, 256, (44, 66, 3), dtype=np.uint8)
    return cv2.resize(texture, (660, 440))


@pytest.mark.parametrize("kind", [None, "blueprint", "decal"])
def test_atomic_webp_and_hot_hit(tmp_path, frame, kind):
    if kind:
        path = tmp_path / f"reward_thumbs/{BMW}_{kind}.webp"
        size = (120, 164)
        args = (tmp_path, BMW, kind, frame, (50, 40, 155, 211))
        save = cache.maybe_cache_reward_thumb
    else:
        path = tmp_path / f"cache/car_thumbs/{BMW}.webp"
        size = (160, 90)
        args = (tmp_path, BMW, frame, (50, 40, 440, 220))
        save = cache.maybe_cache_car_thumb
    replace = os.replace

    def publish(src, dst):
        assert Path(src).parent == path.parent and dst == path
        assert not path.exists() and Path(src).read_bytes()[8:12] == b"WEBP"
        replace(src, dst)

    with patch.object(os, "replace", side_effect=publish) as move, \
            patch.object(cv2, "imencode", wraps=cv2.imencode) as encode:
        assert save(*args)
        move.assert_called_once()
        assert encode.call_args.args[2] == [cv2.IMWRITE_WEBP_QUALITY, 80]
    data = path.read_bytes()
    assert 1024 <= len(data) <= 8192
    assert cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR).shape == (*size[::-1], 3)
    assert list(path.parent.iterdir()) == [path]
    with patch.object(Path, "stat") as stat, patch.object(cv2, "resize") as resize, \
            patch.object(os, "replace") as move:
        assert not save(*args)
        stat.assert_not_called()
        resize.assert_not_called()
        move.assert_not_called()


def test_existing_threshold_and_failed_publish(tmp_path, frame):
    folder = tmp_path / "reward_thumbs"
    folder.mkdir()
    path = folder / f"{BMW}_decal.webp"
    path.write_bytes(b"x" * 301)
    with patch.object(cv2, "imencode") as encode:
        assert not cache.maybe_cache_reward_thumb(tmp_path, BMW, "decal", frame, (0, 0, 155, 211))
        encode.assert_not_called()
    assert path.read_bytes() == b"x" * 301
    broken = folder / f"{BMW}_blueprint.webp"
    broken.write_bytes(b"x" * 300)
    args = (tmp_path, BMW, "blueprint", frame, (0, 0, 155, 211))
    with patch.object(os, "replace", side_effect=PermissionError):
        assert not cache.maybe_cache_reward_thumb(*args)
    assert broken.read_bytes() == b"x" * 300 and not list(folder.glob("*.tmp"))
    assert cache.maybe_cache_reward_thumb(*args)
    assert broken.stat().st_size > 300


def test_root_mapping_and_read_only(tmp_path, frame):
    bundle = tmp_path / "no_backup/ma9_bundle"
    data = tmp_path / "files/ma9_data"
    bundle.mkdir(parents=True)
    data.mkdir(parents=True)
    storage = StoragePaths.android(bundle, data)
    for value in (data, str(data), bundle, storage, NS(storage=storage), NS(bundle_root=bundle)):
        assert cache.resolve_writable_data_root(value) == data
    assert cache.resolve_writable_data_root(None) is None
    assert cache.resolve_writable_data_root(tmp_path / "missing") is None
    data.chmod(0o555)
    try:
        assert cache.resolve_writable_data_root(storage) is None
        assert not cache.maybe_cache_car_thumb(storage, BMW, frame, (0, 0, 440, 220))
        assert not cache.maybe_cache_reward_thumb(bundle, BMW, "decal", frame, (0, 0, 155, 211))
    finally:
        data.chmod(0o755)
    assert not list(data.iterdir()) and not list(bundle.iterdir())


def test_bad_identity_empty_clipped_or_obscured(tmp_path, frame):
    box = (0, 0, 155, 211)
    for cid in (None, "../" + BMW, BMW.upper(), BMW + "0"):
        assert not cache.maybe_cache_car_thumb(tmp_path, cid, frame, box)
        assert not cache.maybe_cache_reward_thumb(tmp_path, cid, "decal", frame, box)
    assert not cache.maybe_cache_reward_thumb(tmp_path, BMW, "unknown", frame, box)
    for invalid in (None, (1, 2), (1, 1, 0, 9), (-2, 0, 155, 211), (600, 300, 155, 211)):
        assert not cache.maybe_cache_car_thumb(tmp_path, BMW, frame, invalid)
        assert not cache.maybe_cache_reward_thumb(tmp_path, BMW, "decal", frame, invalid)
    bind_capture(frame, overlay=(20, 50, 70, 90))
    for image in (None, frame[:0], frame[:, :, 0], frame):
        assert not cache.maybe_cache_car_thumb(tmp_path, BMW, image, (0, 0, 440, 220))
        assert not cache.maybe_cache_reward_thumb(tmp_path, BMW, "decal", image, box)
    assert not list(tmp_path.iterdir())


def test_garage_crop_includes_badge_and_lights_but_excludes_fuel_and_side_panel(tmp_path, frame):
    frame.fill(0)
    frame[35:65, 12:80, 1] = 255
    frame[122:155, 100:170, 2] = 255
    frame[182:, :, 0] = 255
    frame[:, 282:, 0] = 255
    assert cache.maybe_cache_car_thumb(tmp_path, BMW, frame, (0, 0, 440, 220))
    thumb = cv2.imdecode(np.frombuffer((tmp_path / f"cache/car_thumbs/{BMW}.webp").read_bytes(),
                                      np.uint8), cv2.IMREAD_COLOR)
    assert thumb[12, 15, 1] > 220 and thumb[65, 70, 2] > 220
    assert thumb[:, :, 0].max() < 80


def test_full_catalogue_uniqueness_and_frame_reuse(tmp_path, frame):
    picker = CatalogPicker(ROOT, {"blueprint": BMW})
    picker.titles = {BMW: "BMWZ4", NISSAN: "BMWZ4"}
    strip = Strip((200,), 180, 1., frame.shape[1])
    card = Card(200, "Z4", 2, False, None, None, "BMW", "decal")
    with patch.object(cache._writer, "submit") as submit:
        cache_visible_rewards(frame, strip, [card], tmp_path, picker)
        submit.assert_not_called()
        picker.titles.pop(NISSAN)
        for _ in range(2):
            cache_visible_rewards(frame, strip, [card], tmp_path, picker)
        submit.assert_called_once()
        write, crop = submit.call_args.args
        frame.fill(0)
        assert crop.shape == (211, 155, 3) and crop.any()
        write(crop)
    assert (tmp_path / f"reward_thumbs/{BMW}_decal.webp").is_file()


@pytest.mark.parametrize("choices", [{}, {"blueprint": NISSAN}])
def test_engine_keeps_selection_and_caches_unlisted_cards(tmp_path, choices):
    port = NS(host=NS(root=ROOT, data_root=tmp_path), selection_options={"reward_choices": choices},
              tap_dynamic_reward=Mock(return_value=True))
    run = NS(memo=NS(port=port))
    claim_dynamic_reward(run, page(1))
    cache._writer.submit(lambda: None).result(timeout=5)
    assert {p.name for p in (tmp_path / "reward_thumbs").iterdir()} == {
        f"{cid}_blueprint.webp" for cid in (NISSAN, BMW)}
    if choices:
        port.tap_dynamic_reward.assert_called_once_with(820, 410)
    else:
        port.tap_dynamic_reward.assert_not_called()


def test_stable_panel_caches_before_selection_without_a_preference(tmp_path):
    obs = page(1).obs
    with patch.object(dynamic, "click", return_value=False) as click:
        outcome = dynamic.confirm_dynamic(
            NS(), NS(reason=dynamic.CHOICE), storage=StoragePaths.android(ROOT, tmp_path),
            capture_fn=lambda _: obs.frame, ocr_fn=lambda *_: obs.rows, sleep=lambda _: None)
    assert outcome == "selection_click_failed"
    click.assert_called_once()
    cache._writer.submit(lambda: None).result(timeout=5)
    assert (tmp_path / f"reward_thumbs/{NISSAN}_blueprint.webp").is_file()


def test_queue_failure_never_changes_preferred_tap(tmp_path):
    port = NS(host=NS(root=ROOT, data_root=tmp_path), tap_dynamic_reward=Mock(return_value=True),
              selection_options={"reward_choices": {"blueprint": NISSAN}})
    with patch.object(cache._writer, "submit", side_effect=RuntimeError):
        claim_dynamic_reward(NS(memo=NS(port=port)), page(1))
    port.tap_dynamic_reward.assert_called_once_with(820, 410)
    assert not list(tmp_path.iterdir())
