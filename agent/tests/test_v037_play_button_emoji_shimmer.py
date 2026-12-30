"""Ticket glyphs may vary between OCR passes. Prices and blue tokens always veto."""
import os
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from ma9_agent.daily_start_label import verified_start_rows
from ma9_agent.engine import mp_pages
from ma9_agent.engine.evidence import Observation
from ma9_agent.viewport import capture_canvas, layout_of_frame
from test_v036_mp_fuel_and_probes import ROOT, _button_frame, _word


BUTTON = (972, 608, 268, 85)
DEBUG = ROOT / "debug" if (ROOT / "debug").is_dir() else ROOT.parents[1]
RUN8 = DEBUG / "v026_dual_qa_20261229/qa125_mumu/run8.png"
HALT = DEBUG / "codex_pipeline/runs/v036_wave1/mumu_cups_price_halt.png"


def _blocked(page):
    assert page.facts["blocked"] == "currency_guard:price_on_play_button"
    assert not page.facts["playable"] and not page.facts["pulse"]
    assert not {"发车", "票券发车"}.intersection(page.controls)


def _ready(page, cost):
    assert page.facts["blocked"] is None and page.facts["playable"] is True
    assert page.facts["price"] == cost and type(page.facts["fuel"]) is int
    assert (page.facts["fuel"], page.facts["tank"]) == (5, 5)
    assert page.controls["票券发车"].label == "开始" and "发车" not in page.controls


@pytest.mark.parametrize("mark", list("今令又AY🎫😂😄"))
@pytest.mark.parametrize("cost", [1, 2])
def test_merged_and_split_ticket_need_matching_cost(mark, cost):
    layout = layout_of_frame(_button_frame().frame)
    for rows in ([_word(f"开始{mark}{cost}")],
                 [_word(f"开始{mark}", w=78), _word(str(cost), 1134, 634, 16, 22)]):
        assert verified_start_rows(layout, rows, cost) == [dict(rows[0], text="开始")]
        for wrong in (0, 3-cost, None, True):
            assert verified_start_rows(layout, rows, wrong) is None


def _detail(old, fresh, *, cost=1, blue=False):
    obs = _button_frame(_word(old))
    if blue:
        obs.frame[636:658, 1010:1030] = (245, 125, 15)

    def read(frame, roi):
        return [_word(fresh)] if roi == BUTTON else []

    with patch.object(mp_pages, "ticket_cost", return_value=cost):
        return mp_pages.detail(obs, root=ROOT, read_part=read)


@pytest.mark.parametrize("unsafe", [
    *(f"开始😂{n}" for n in range(3, 10)), "开始😂11", "开始😂15", "开始😂20", "开始 A 50", "开始😄75",
    *(f"开始{symbol}1" for symbol in "¥￥$€£"), "蓝币", "购买", "跳过", "补油", "开始😄2",
])
def test_either_pass_vetoes_on_first_frame(unsafe):
    _blocked(_detail("开始今！", unsafe))
    _blocked(_detail(unsafe, "开始😂1"))


@pytest.mark.parametrize("cost", [None, 1])
def test_blue_token_always_vetoes(cost):
    _blocked(_detail("开始今！", "开始😂1", cost=cost, blue=True))


@pytest.mark.parametrize("fresh,cost", [("开始😂1", 1), ("开始😄2", 2)])
def test_white_sweep_without_template_can_only_wait(fresh, cost):
    page = _detail("开始今！", fresh, cost=None)
    assert page.facts["blocked"] is None and page.facts["pulse"]
    assert not page.facts["playable"] and not {"发车", "票券发车"}.intersection(page.controls)
    _ready(_detail("开始今！", fresh, cost=cost), cost)


@pytest.mark.parametrize("path", [HALT, RUN8], ids=["pulse", "run8"])
def test_onnx_cups_capture_and_local_ticket_reread(path):
    if not path.is_file():
        pytest.skip(f"Local capture missing: {path.name}")
    from tools.replay_android_ocr import AndroidReplayOcr
    from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY

    models = os.getenv("MA9_OCR_MODELS") or DEBUG.parent / "assets/resource/model/ocr"
    ocr = AndroidReplayOcr(models)
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR))
    rows = tuple(ocr(frame))

    def replay(words, read_part=ocr):
        catalog = DEFAULT_REGISTRY.catalog_for(root=ROOT, read_part=read_part,
            read_line=lambda f, roi, **kw: ocr(f, roi, only_rec=True, **kw))
        seen = catalog.read(Observation(1, 0., frame, words))
        assert seen.page == "detail" and seen.facts["tickets"] == 10
        return seen.read

    page = replay(rows)
    if path == HALT:
        assert page.facts["pulse"] and page.facts["blocked"] is None
        assert not page.facts["playable"] and "票券发车" not in page.controls
        return
    _ready(page, 1)
    # Keep the actual ticket template, fuel crop and meter. Replace only button OCR.
    other = tuple(w for w in rows if not (w["box"][0] >= 972 and w["box"][1] >= 608))
    for old, fresh in (("开始今！", "开始😂1"), ("开始😂", "开始😂1"), ("开始今！", "开始😄2")):
        button = Mock(return_value=[_word(fresh)])

        def read(f, roi):
            return button() if roi == BUTTON else ocr(f, roi)

        with patch.object(mp_pages, "_fuel", wraps=mp_pages._fuel) as fuel:
            result = replay((*other, _word(old)), read)
            button.assert_called()
            if fresh.endswith("2"):
                _blocked(result)
            else:
                _ready(result, 1)
                fuel.assert_called_once()
