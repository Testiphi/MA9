"""League-scoped car exclusions used before opening cards and accepting car details."""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from .models import League
from .mp_card_screen import _norm_car_key, is_blueprint_modal_open, match_priority_car_index
from .mp_classic_screen import read_mp_detail_status, selected_league
from .mp_detail_match import detail_identity, performance_gate, position_title
from .viewport import layout_of_frame


def normalized_exclusions(value):
    if not isinstance(value, Mapping):
        return {}
    result = {}
    for league in League:
        names = value.get(league.label)
        if isinstance(names, Sequence) and not isinstance(names, (str, bytes)):
            valid = tuple(dict.fromkeys(name.strip() for name in names if isinstance(name, str) and name.strip()))
            if valid:
                result[league.label] = valid
    return result


class CarExclusions:
    def __init__(self, strategy, player_league, rank_catalog=None):
        configured = normalized_exclusions(strategy.get("disabled_by_league"))
        session = configured.get(player_league, ())
        self.by_league = {
            league.label: tuple(dict.fromkeys((*session, *configured.get(league.label, ()))))
            for league in League
        }
        aliases = strategy.get("name_aliases")
        self.aliases = aliases if isinstance(aliases, Mapping) else {}
        known = rank_catalog if configured and rank_catalog is not None else ()
        self.catalog_names = {_norm_car_key(row[0], self.aliases) for row in known}

    def active(self, target_league):
        return bool(self.by_league.get(target_league))

    def excludes(self, target_league, *names):
        banned = self.by_league.get(target_league, ())
        if not banned:
            return False
        for name in names:
            if not name:
                continue
            key = _norm_car_key(name, self.aliases)
            for blocked in banned:
                blocked_key = _norm_car_key(blocked, self.aliases)
                if key != blocked_key and key in self.catalog_names and blocked_key in self.catalog_names:
                    continue
                if match_priority_car_index(name, (blocked,), aliases=self.aliases) is not None:
                    return True
        return False

    def priorities(self, target_league, names):
        return [name for name in names if not self.excludes(target_league, name)]

    def slot_catalog(self, target_league, catalog):
        if not self.active(target_league):
            return catalog
        return [row for row in catalog if not self.excludes(target_league, row[0])]

    def detail_reason(self, target_league, title, model, words, frame, catalog, *, slot=False):
        """Fail closed when the open car cannot be identified independently of the list."""
        if not self.active(target_league):
            return None
        if title is None:
            labels, _ = detail_identity(words, frame=frame)
            title = position_title(words) if slot else " ".join(text for _, _, text in sorted(labels))
        if self.excludes(target_league, title, model):
            return "car_disabled"
        if not _norm_car_key(title):
            return "disabled_identity_unverified"
        if catalog:
            observed = performance_gate(catalog, title, None).get("model")
            if not observed or (model is not None and model != observed):
                return "disabled_identity_unverified"
            if self.excludes(target_league, observed):
                return "car_disabled"
        return None


def same_weak_detail(frame, rows, model, rating, fuel, *, is_dimmed):
    """Evidence for Back only. None permits a static reread, never input."""
    from .gauntlet_guard import Halt, Sample, require_clear
    from .mp_classic_screen import (_DETAIL_FORBIDDEN_ACTION_TOKENS, _DETAIL_PLAY_TOKENS,
                                    MP_DETAIL_PLAY_BTN_ROI_720P)
    from .mp_event_screen import _back_arrow
    from .screen_evidence import Evidence

    try:
        require_clear(Sample(frame, rows, None, None))
    except Halt:
        return False
    text = Evidence.read(rows).all_text.upper()
    if any(token in text for token in _DETAIL_FORBIDDEN_ACTION_TOKENS):
        return False
    if (not _back_arrow(frame) or selected_league(frame) is not None
            or is_dimmed(frame) or is_blueprint_modal_open(frame)
            or position_title(rows) != model or detail_identity(rows)[1] != rating):
        return False
    detail = read_mp_detail_status(frame, rows, bgr=True, require_verified_fuel=True)
    if not fuel or detail.fuel_cur != fuel:
        return False
    if detail.playable:
        return True
    # During the green button's pale pulse, the normal lit detector rejects
    # it. Only postpone Back on an otherwise complete, unchanged vehicle page.
    if (not detail.play_button_lit and not detail.blocked_by_star_up_or_unlock
            and not detail.blocked_reason and detail.touchdrive_on is not None
            and detail.play_button_text in _DETAIL_PLAY_TOKENS):
        x, y, w, h = layout_of_frame(frame).roi_xywh_to_canvas(
            MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
        b, g, r = frame[y:y+h,x:x+w].transpose(2,0,1)
        if ((b>=96)&(b<=165)&(g>=245)&(r>=205)&(r<=238)).mean()>.80:
            return None
    return False
