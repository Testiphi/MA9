"""Read-only explanations from selection evidence, never inputs to selection."""
from collections.abc import Mapping
from dataclasses import replace


_LABELS = {
    "无油": ("no_oil", "no_fuel", "no_fuel_indicator"),
    "分数未达标": ("below_floor", "below_rank_floor"),
    "未解锁": ("locked_or_star_up", "locked_or_upgrade", "higher_league", "locked"),
}
_REASONS = {key: label for label, keys in _LABELS.items() for key in keys}
_AVOIDED = "已避开右侧获取图纸附属卡"


def _reason(item):
    detail = item.get("detail") or {}
    if detail.get("blocked_by_star_up_or_unlock"):
        return "locked_or_star_up"
    card = item.get("card") or item
    if detail.get("fuel_cur") == 0 or card.get("fuel_status") == "NO_OIL":
        return "no_oil"
    perf = item.get("performance") or {}
    reason = item.get("reason") or (item.get("strength") or {}).get("reason") or perf.get("reason")
    if reason in _REASONS:
        return reason
    if reason not in (None, "", "ready") or item.get("uncertain"):
        return None
    score = item.get("score", perf.get("rating"))
    maximum = item.get("max_score", item.get("maximum", perf.get("max_rank")))
    if type(score) is int and type(maximum) is int and 0 < score * 10 <= maximum * 9:
        return "below_floor"


def explain_preview_candidates(candidates, *, selected_id=None) -> list[dict]:
    """Keep source ordinals separate from physical slots. Omit unverified and selected cars."""
    rows = []
    for index, candidate in enumerate(candidates or (), 1):
        item = candidate if isinstance(candidate, Mapping) else getattr(candidate, "__dict__", {})
        card = item.get("card") or item
        vehicle = card.get("vehicle_id")
        if (selected_id and vehicle == selected_id) or item.get("selected"):
            continue
        reason = _reason(item)
        if reason:
            row = dict(index=index, slot=card.get("slot"), vehicle_id=vehicle, reason=reason, label=_REASONS[reason])
            if item.get("detail") and _left_body(card):
                row["anchor_note"] = _AVOIDED
            rows.append(row)
    return rows


def format_preview_skip_table(rows, *, selected=False, avoided=False, first=True) -> str:
    if rows:
        parts = [f"#{r['index']} {r['label']}" if r.get("index") else f"{r['label']}×{r['count']}"
                 for r in rows[:6]]
        if len(rows) > len(parts):
            parts.append(f"另有{len(rows)-len(parts)}条记录")
        avoided = avoided or any(r.get("anchor_note") == _AVOIDED for r in rows)
        text = "候选跳过明细：" + "；".join(parts)
    elif selected:
        text = "首辆候选即达标可用" if first else "已选中可用车辆"
    else:
        text = "暂无候选跳过记录"
    return text + (f"（{_AVOIDED}）" if avoided else "")


def _left_body(card):
    box, point = card.get("box"), card.get("safe_target")
    if not isinstance(box, (list, tuple)) or not isinstance(point, (list, tuple)):
        return False
    if len(box) != 4 or len(point) != 2 or not all(isinstance(v, (int, float)) for v in (*box, *point)):
        return False
    x, y, w, h = box
    return x < point[0] < x + w / 2 and y < point[1] < y + h


def _add_counts(rows, counts):
    # Aggregates have no known slot or order. Classic also counts some attempts individually.
    for name, value in counts.items():
        reason = name.removesuffix("_count")
        if reason in _REASONS and type(value) is int:
            label = _REASONS[reason]
            recorded = sum(1 for r in rows if r.get("index") and r["label"] == label)
            if value > recorded:
                rows.append(dict(reason=reason, label=label, count=value - recorded))


def _event_cards(pages):
    # Adjacent viewports overlap. Keep unidentified cards separate.
    seen = set()
    for page in pages or ():
        for card in page:
            key = card.get("vehicle_id")
            if key and key in seen:
                continue
            seen.add(key)
            yield card


def with_preview(selection, result=None):
    """Decorate the completed Selection, preserving the port's facts and all decisions."""
    facts = selection.facts
    raw = facts.get("raw") or facts
    ready = selection.choice.value == "ready"
    selected_id = facts.get("vehicle_id")
    summary = getattr(result, "summary", None)
    counts = raw.get("card_counts") or facts.get("picker_counts") or {}
    first = avoided = False
    if "attempts" in raw or "card" in raw:
        attempts = raw.get("attempts") or []
        candidates = attempts[:-1] if ready else attempts
        first = len(attempts) == 1 and not raw.get("star_up_skips")
        avoided = ready and _left_body(raw.get("card") or {})
    elif summary:
        candidates = summary.candidates_seen
        counts = {}
        first = bool(candidates and selected_id and candidates[0].vehicle_id == selected_id)
        avoided = ready and result.candidate is not None
    else:
        candidates = _event_cards(facts.get("event_pages"))
        # Trial and Weekend only return READY after guarded body taps. Their adapters
        # retain last-page counts or pool size, not the full successful survey.
        avoided = ready and bool(selected_id and ("picker_counts" in facts or "cars" in facts))
        first = counts.get("ready_count") == 1 and not any(counts.get(k) for k in ("swipes", "rewinds", "uncertain"))
    rows = explain_preview_candidates(candidates, selected_id=selected_id)
    _add_counts(rows, counts)
    text = format_preview_skip_table(rows, selected=ready, avoided=avoided,
                                     first=first and not facts.get("weak_fallback"))
    return replace(selection, facts=dict(facts, preview_skip_rows=rows, preview_skip_summary=text))
