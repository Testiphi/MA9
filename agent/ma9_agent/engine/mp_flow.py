"""Shared multiplayer chart. Reconcile observes uncertain starts after a restart."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from types import MappingProxyType
from typing import Any, Callable, Mapping, Protocol

from ..mp_event_pool import Event
from . import ledger as L
from .chart import Budget, Chart, Engine, Fail, Finish, Go, Interrupt, Outcome, Press, State, Wait
from .evidence import Car, Risk, Vote
from .gateway import Effect, Gateway, Stopped
from .menu_evidence import navigation_risk
from .mp_pages import CLASSIC
from .mp_picker import retry_trial
from .nav import make_navigate_state, menu_exit_wait
from .overlay_pages import handle_notice
from .picker import pick_car, resume_trial
from .recovery import DAY, Fault, FaultError, next_game_day
from .result_candidates import complete_result_probe
from .solo_finish import RETURN_MENUS, SoloFinish, clock_mark, native_solo, record_result
from .start_button_readiness import LitWindow, stable_start

F = frozenset


class Choice(str, Enum):
    READY = "ready"      # The detail page of a suitable car is open.
    EMPTY = "empty"      # No suitable car has fuel. Waiting is the only free remedy.
    UNSURE = "unsure"    # The list could not be read to the end.


class Drive(str, Enum):
    FINISHED = "finished"
    LOST = "lost"        # The driver gave up. The race may still be running.


@dataclass(frozen=True)
class Selection:
    choice: Choice
    reason: str = ""
    score: int | None = None
    facts: Mapping[str, Any] = field(default_factory=dict)
    fault: Fault = Fault.TRANSIENT     # What an unsure answer is a symptom of, if the selection could tell.
    car: Car | None = None             # Of a ready one: the car on the page that the selection saw last.


class MultiplayerPort(Protocol):
    """The two activities that stay outside the chart. Neither may press Start."""

    def choose(self, league: str) -> Selection: ...

    def drive(self, entered: Callable[[], None], *, joining: bool) -> Drive: ...


@dataclass(frozen=True)
class Goal:
    """Any reached target ends the job. Without a target it runs until stopped."""

    milestone: int | None = None
    rating: int | None = None
    rank: int | None = None
    leagues: frozenset[str] = F()
    allowed_leagues: frozenset[str] = F()
    combine: str = "any"
    optional_milestone: bool = False

    def reached(self, facts: Mapping) -> bool:
        ms_hit = self.milestone is not None and (facts.get("milestone") or 0) >= self.milestone
        rt_hit = self.rating is not None and (facts.get("rating") or 0) >= self.rating
        rk = facts.get("rank")
        rk_hit = self.rank is not None and type(rk) is int and 0 < rk <= self.rank
        lg_hit = facts.get("league") in self.leagues
        if self.combine == "milestone_and_league":
            return bool(ms_hit and lg_hit)
        if self.combine == "league_and_rank":
            return bool(lg_hit and rk_hit)
        return bool(ms_hit or rt_hit or rk_hit or lg_hit)

    def readable(self, facts: Mapping) -> bool:
        return ((self.milestone is None or self.optional_milestone or facts.get("milestone") is not None)
                and (self.rating is None or facts.get("rating") is not None)
                and (self.rank is None or facts.get("rank") is not None))

def _standing(kind: str, raw: Mapping) -> dict[str, Any] | None:
    from ..models import League
    from ..mp_event_screen import TRIAL_TIERS

    tiers = [t.label for t in League] if kind == "classic" else TRIAL_TIERS
    league, rating = raw.get("league"), raw.get("rating")
    if league not in tiers or type(rating) is not int or rating <= 0:
        return None
    return {"league": league, "rating": rating, "title": raw.get("title")}

def rating_loss(kind: str, before: Mapping, after: Mapping) -> str | None:
    """Why the series must not go on after this race. A gain never buys a later loss."""
    if kind == "weekend":
        if before.get("title") != after.get("title"):   # The weekend series has a rating, but no leagues.
            return "系列赛已变化"
        return "掉分保护" if after["rating"] < before["rating"] else None
    from ..models import League
    from ..mp_event_screen import TRIAL_TIERS

    old, new = _standing(kind, before or {}), _standing(kind, after or {})
    if old is None or new is None:
        return "评级未确认"
    if kind == "trial" and (not old["title"] or new["title"] != old["title"]):
        return "系列赛已变化"
    tiers = [t.label for t in League] if kind == "classic" else TRIAL_TIERS
    if tiers.index(new["league"]) < tiers.index(old["league"]):
        return "降段保护"
    if new["rating"] < old["rating"]:
        return "掉分保护"
    return None


@dataclass
class Round:
    port: MultiplayerPort
    goal: Goal
    guard: str | None = None    # Whose rule protects the rating: classic, trial or weekend.
    series: str = CLASSIC       # The name of its hub card, which its introduction repeats.
    preview: bool = False
    before_launch: Callable[..., str | None] | None = None
    on_settled: Callable[[Mapping[str, Any]], None] | None = None
    require_post_lobby: bool = False
    shut: Vote = field(default_factory=lambda: Vote(3))
    lobby: dict = field(default_factory=dict)
    selection: Selection | None = None
    lit_window: LitWindow | None = field(default=None, init=False)
    rejected_trial: dict[str, bool] = field(default_factory=dict)  # Vehicle key -> confirmed dry.
    detail: dict = field(default_factory=dict)
    result: dict = field(default_factory=dict)
    detail_retry: bool = False
    driven: bool = False        # The driver had this race before, so it is already under way.
    slice_due: Callable[[], bool] | None = None

def press(control: str, effect: Effect): return lambda run, now: Press(control, effect)
def go(state: str): return lambda run, now: Go(state)

def at_hub(run, now):
    memo = run.memo
    run.purse.read(now.facts)
    if memo.shut.push(run.arrived if memo.series in now.facts["closed"] else None):   # Frames without a break.
        return Finish("closed")
    return Press(memo.series, Effect.OPEN)  # Held as long as the card is not legible.

def at_introduction(run, now):
    run.memo.lobby = {}
    return Go("lobby") if now.facts["series"] == run.memo.series else Press("返回", Effect.BACK)

def at_lobby(run, now):
    memo, facts = run.memo, now.facts
    if now.page == "garage":
        if memo.series == CLASSIC and facts.get("view_pending"):
            return Wait("garage_view_settling")
        return Go("choose") if memo.lobby and run.inputs else Press("返回", Effect.BACK)
    if facts["series"] != memo.series:
        return Fail(Fault.LOST, "another_series")
    run.purse.monitor(facts)
    if not facts["league"] or not memo.goal.readable(facts):
        return Wait("league_or_goal_unreadable")
    if memo.goal.allowed_leagues and facts["league"] not in memo.goal.allowed_leagues:
        return Finish("league_out_of_scope", dict(facts))
    if memo.guard:
        if facts["rating"] is None and memo.series == CLASSIC:
            return Wait("rating_unreadable")  # Only a rotating series starts without a rating.
        if loss := judge(run, facts):
            return Finish("guarded", dict(facts, guard=loss))
    memo.lobby = dict(facts)
    if memo.goal.reached(facts):
        return Finish("goal", facts)
    # The session of a rotating series compares its introduction with the car list, so it opens the list itself.
    if now.page == "lobby" and run.inputs > 0 and (run.clock.monotonic() - run.last_input_at) < 2.2:
        return Wait("waiting_mp_garage")
    return Press("选车", Effect.OPEN) if now.page == "lobby" else Go("choose")

def at_lobby_menu(run, now):
    if now.page == "home":
        run.memo.lobby = {}
        return Go("approach")
    hold = Wait("entering_garage") if run.memo.lobby else menu_exit_wait(run, now, multiplayer=True)
    return hold or Press("返回", Effect.BACK)


def judge(run, facts) -> str | None:
    """Compare the first readable standing with the last start and persist the verdict across restarts."""
    kind, last = getattr(run.memo, "guard", None), run.last_race
    if not kind or last is None:
        return None
    now, known = run.clock.wall(), last.facts.get("guard")
    if known is not None:
        return known if known and now < next_game_day(last.updated) else None
    if facts.get("rating") is None or not facts.get("league"):
        return None                 # Left for the next introduction. No start happens before that one.
    if last.facts.get("rating") is None or now - last.updated > DAY:
        return None                 # The first rating of a cycle, or a race too old to explain a change.
    loss = rating_loss(kind, last.facts, facts)
    run.remark(last, guard=loss or "")
    return loss

def choose(run):
    if not (memo := run.memo).lobby.get("league"):
        return Fail(Fault.TRANSIENT, "league_unverified")
    picked = memo.selection = retry_trial(memo) if memo.rejected_trial else pick_car(memo)
    from .car_picker.picker import picker_diagnostics
    run.log("choice", choice=picked.choice.value, **picker_diagnostics(picked.reason, picked.facts.get("picker_counts")), score=picked.score)
    if picked.choice is Choice.READY:
        return Go("launch")
    if picked.choice is Choice.EMPTY:
        dry = bool(memo.rejected_trial) and all(memo.rejected_trial.values())
        return Finish("empty", dict(picked.facts, reason=picked.reason, lobby=dict(memo.lobby), retry_dry=dry))
    retry = {"detail_not_confirmed", "detail_identity_mismatch", "car_not_ready", "garage_unexpected_page",
             "trial_lobby_unverified", "trial_garage_not_opened"}
    if (memo.series in (CLASSIC, Event.TRIAL.value) and picked.fault is Fault.TRANSIENT and not memo.detail_retry
            and not memo.rejected_trial and not run.launched and not run.permit and picked.reason.partition(":")[0] in retry):
        memo.detail_retry, memo.selection = True, None
        return Go("approach")
    return Fail(picked.fault, "choice:" + picked.reason)


def reselect(run, trial_key=None):
    memo = run.memo
    if not trial_key and getattr(memo, "reselected", False):
        return Finish("empty", dict(reason="another_car"))
    if getattr(run, "launched", False) or getattr(memo, "refill_attempted", False):
        return Fail(Fault.SPENDING, "another_car")

    def backed(facts, sent):
        if trial_key:
            car = Car.of(facts)
            memo.rejected_trial[trial_key] = sent and car.fuel == 0 and car[:3] == memo.selection.car[:3]
        memo.reselected, memo.selection = True, None
    return Press("返回", Effect.BACK, on_dispatch=backed)


def at_detail(run, now):
    memo, facts, picked = run.memo, now.facts, run.memo.selection
    if picked is None and getattr(memo, "reselected", False):
        return Wait("returning_to_garage")
    balance = run.purse.monitor(facts)
    trial = getattr(memo, "series", None) == Event.TRIAL.value
    car, chosen = Car.of(facts), picked.car
    if chosen is None:
        return Fail(Fault.TRANSIENT, "chosen_car_not_identified")     # This page may not complete it. Choose again.
    doubt = car.doubt(chosen)
    if trial and (doubt == "another_car" or car.fuel == 0 or facts.get("blocked") == "car_unavailable_in_league"):
        from .car_picker import canonical_car_key
        if run.streak < 3 or not now.complete or now.obs.ocr_reused or now.risk.level != Risk.CLEAR:
            return Wait("confirm_trial_car")
        key = canonical_car_key(picked.facts.get("vehicle_id"))
        if not key or key in memo.rejected_trial or run.permit:
            return Fail(Fault.TRANSIENT, "trial_identity_unconfirmed")
        return reselect(run, key)
    if car.fuel == 0 or (not memo.preview and facts["touchdrive"] is not True):
        return Fail(Fault.TRANSIENT, "car_not_ready")
    if doubt == "another_car":
        return reselect(run)
    if not facts["playable"] or (not memo.preview and not facts.get("start_lit")) or facts.get("price") not in (None, 0):
        return Wait("start_not_lit")
    if doubt:
        return Wait(doubt)
    memo.detail = dict(facts)
    if memo.preview:
        return Finish("preview", dict(facts, lobby=dict(memo.lobby), selection=dict(picked.facts),
                                      balance=balance, car_score=picked.score))
    # Selection can outlast the remaining slice. Never reserve a new start in that case.
    if getattr(memo, "slice_due", None) and memo.slice_due():
        return Finish("goal", dict(reason="task_slice_reached", lobby=dict(memo.lobby)))
    if memo.before_launch is not None:
        if veto := memo.before_launch(memo.lobby, picked, facts, balance):
            return Finish("cycle_withheld", dict(facts, phase=veto, lobby=dict(memo.lobby)))
    return Press("发车", Effect.START_RACE, then="matching", facts=dict(
        before=balance, car=car.or_else(chosen), score=picked.score, price=0, free_play_verified=True,
        **{k: memo.lobby.get(k) for k in ("title", "league", "rating")}))


REFUSAL = 5       # Identical frames of the dialog.
QUICK = 10.0      # Seconds in which no race can be loaded, driven and over.


def accepted(then: str | None = None):
    """The game looks for opponents. A crash later on no longer makes the start doubtful."""
    def handle(run, now):
        if not now.facts.get("matchmaking"):
            return Wait("something_is_loading")     # Also shown by a client that starts or changes pages.
        run.idle_until = now.obs.at
        if run.race and run.race.phase in (L.ARMED, L.PRESSED):
            run.saw(L.ACCEPTED)
        return Go(then) if then else Wait("race_accepted")
    return handle


def entered(run):
    """A race is in view. Of one whose result was seen before this says nothing new."""
    if run.race and run.race.phase in (L.ARMED, L.PRESSED, L.ACCEPTED):
        if native_solo(run):
            run.saw(L.ENTERED, solo_start_sent=run.race.phase == L.PRESSED and run.memo.driven is True)
        elif run.permit and run.permit.used and run.permit.entry is run.race:
            run.saw(L.ENTERED, mp_start_sent=True)
        else:
            run.saw(L.ENTERED)


def loaded(then: str | None = None):
    """The track or the race itself is in view. No message of the server can undo this start any more."""
    def handle(run, now):
        entered(run)
        return Go(then) if then else Wait("race_loaded")
    return handle


def _own_pending_start(run, now) -> bool:
    entry = run.race
    return bool(entry is not None and entry.phase in (L.ARMED, L.PRESSED, L.ACCEPTED)
                and entry.id == run.start and not getattr(run.memo, "driven", False)
                and run.arrived - run.idle_until <= QUICK)


def dismiss_server_error(run, now):
    """Safely close a verified server-error modal without re-authorizing a launch."""
    ok = now.facts.get("dismissible", bool(now.facts.get("code") and "X" in now.read.controls))
    if not ok or not now.obs.complete or now.obs.ocr_reused or now.obs.reused_from is not None:
        return Wait("unreadable_refusal")
    return Press("X", Effect.DISMISS)


def refused(run, now):
    """Separate safe dismissal from authorizing retry of a freshly awaited pending start."""
    ok = now.facts.get("dismissible", bool(now.facts.get("code") and "X" in now.read.controls))
    if not ok or not now.obs.complete or now.obs.ocr_reused or now.obs.reused_from is not None:
        return Wait("unreadable_refusal")
    if run.race and run.race.phase in (L.ARMED, L.PRESSED, L.ACCEPTED) and run.streak < REFUSAL:
        return Wait("confirming_refusal")
    if _own_pending_start(run, now):
        if not now.facts.get("code"):
            return Wait("unreadable_refusal")
        run.saw(L.REJECTED, code=now.facts["code"])
        return Go("refused")
    return Press("X", Effect.DISMISS)


def drive(run):
    # Without its own fresh start this run meets a race that is already under way.
    joining = run.permit is None or run.memo.driven
    run.memo.driven = True
    outcome = run.memo.port.drive(lambda: entered(run), joining=joining)
    run.log("drive", outcome=outcome.value, joining=joining)
    return Go("settle" if outcome is Drive.FINISHED else "reconcile")


def result(control: str, effect: Effect, *, overwrite_coins: bool = True):
    """A result page belongs to the open start, because no second one can exist. Without one it is left over from
    an older race, and what it says must not become the receipt of the next."""
    def handle(run, now):
        if run.race:
            if run.race.phase != L.FINISHED and run.streak < 2 and not complete_result_probe(now):
                return Wait("confirm_result")
            if native_solo(run):
                run.saw(L.FINISHED, witness=now.page)
                return Press(control, effect, on_dispatch=record_result(run.memo.result, now.page))
            for k, v in now.facts.items():
                if v is not None and (overwrite_coins or k != "coins_earned" or "coins_earned" not in run.memo.result):
                    run.memo.result[k] = v
            run.saw(L.FINISHED)
        return Press(control, effect)
    return handle


def busy(run, now):
    """The race is in view, so a menu seen before was not the end of it."""
    return Wait("race_running")


PAYOUT = 15.0     # Recovery of races with no finish witness or inconsistent legacy receipts.


def _log_loot_return(run, now):
    obs = now.obs
    end = obs.at if obs.done is None else obs.done
    recognized = end if obs.ocr_done is None else obs.ocr_done
    samples = min(run.streak, run.purse.samples)
    missing = [k for k in ("blue_tokens", "coins") if now.facts.get(k) is None]
    run.log("loot_return_wallet", page=now.page, missing=missing, samples=samples,
            blue_read="blue_tokens" not in missing, coins_read="coins" not in missing,
            reused=obs.ocr_reused, rechecked=bool(now.facts.get("wallet_rechecked")),
            capture_ms=round(1000*(end-obs.at)), ocr_ms=round(1000*(recognized-end)),
            watched_ms=round(1000*run.watched))


def returned(run, now):
    """Close a witnessed finish on the first clean menu. Unwitnessed races require uninterrupted recovery."""
    memo, entry = run.memo, run.race
    if entry is None:
        return Finish("uncredited", dict(reason="no_open_start"))
    if not entry.certain:
        if (now.page == "detail" and not getattr(memo, "driven", False)
                or now.page not in RETURN_MENUS or run.streak < 3 or run.watched < QUICK
                or not now.obs.complete or now.obs.ocr_reused or now.obs.reused_from is not None
                or not now.spec or now.spec.modal or now.spec.hazard):
            return Wait("no_evidence_of_a_race")
        run.saw(L.FINISHED, witness="menus")
        return settled(run, None, run.purse.monitor(now.facts), now.facts)
    if (run.streak < 1 or now.page not in RETURN_MENUS or not now.obs.complete or now.obs.ocr_reused
            or (now.obs.done is not None and now.obs.done - now.obs.at > Engine.GAP)
            or now.obs.reused_from is not None or now.read.provisional or not now.spec or now.spec.modal or now.spec.hazard):
        return Wait("confirming_return")
    risk = now.risk
    if run.job == "daily.loot" and now.page == "loot_hub" and (button := now.read.controls.get("选车")):
        risk = navigation_risk(now, button)
    if risk.level >= Risk.DIALOG:
        return Wait("return_dialog")
    # A menu alone cannot free a start before the finish witness.
    if entry.phase != L.FINISHED and run.watched < PAYOUT:
        return Wait("no_finish_witness")
    balance = run.purse.monitor(now.facts)
    coins, before = memo.result.get("coins_earned"), entry.facts.get("before")
    if not (native_solo(run) or entry.facts.get("mp_start_sent")):
        if None in balance:
            balance = None
        elif (before and before[1] is not None and coins is not None
              and balance[1] - before[1] < coins and run.watched < PAYOUT):
            return Wait("pending_legacy_payout")
    if run.job == "daily.loot":
        from .loot_wallet import reconcile_loot_coins
        memo.result["coins_earned"] = coins = reconcile_loot_coins(memo, before, balance, coins)
        _log_loot_return(run, now)
    solo = SoloFinish.at_return(run, now, True) if native_solo(run) else None
    if (getattr(memo, "guard", None) and getattr(memo, "require_post_lobby", False) and now.page in ("lobby", "series")
            and (now.facts.get("rating") is None or not now.facts.get("league")) and run.watched < PAYOUT):
        return Wait("post_rating_unreadable")
    if entry.phase != L.FINISHED:
        run.saw(L.FINISHED, witness="menus")
    return settled(run, coins, balance, now.facts, solo=solo)


def settled(run, coins, balance, facts=MappingProxyType({}), *, source="result", solo: SoloFinish | None = None):
    """Close the race. Only the ledger decides whether it was a round or merely a race that is over."""
    memo, result = run.memo, run.memo.result
    before = run.race.facts.get("before") if run.race else None
    time = clock_mark(solo.timer) if solo else "".join(filter(str.isdigit, result.get("race_time") or ""))
    marks = (time, result.get("finish_rank")) if time else ()
    entry = run.settle(coins=coins, after=balance, marks=marks, source=source, **({"solo": solo} if solo else {}))
    post = {k: facts.get(k) for k in ("series", "title", "league", "raw_league", "unranked", "rating",
                                      "milestone", "rank") if facts.get(k) is not None}
    sel = getattr(memo, "selection", None)
    out_facts = dict(
        result,
        coins=entry.facts.get("coins"),
        reason=entry.facts.get("reason"),
        guard=judge(run, facts),
        before=before,
        after=balance,
        lobby=dict(getattr(memo, "lobby", None) or {}),
        post_lobby=post,
        selection=dict(sel.facts) if sel is not None else {},
        detail=dict(getattr(memo, "detail", None) or {}),
    )
    if solo or entry.facts.get("mp_start_sent"):
        # Never let an uncertain display amount leak into an earning callback or status message.
        out_facts.update(coins_earned=entry.facts.get("coins"), coins_known=entry.facts.get("coins_known") is True,
                         solo_finish=entry.facts.get("solo_finish") is True)
    on_settled = getattr(memo, "on_settled", None)
    if entry.phase == L.BOOKED and on_settled is not None:
        if solo and run.job != "daily.loot":
            try:
                on_settled(out_facts)
            except Stopped:
                raise
            except Exception as exc:
                # The start is already closed. A generic retry could issue another ticketed start.
                raise FaultError(Fault.HOST, "solo_settlement_callback_failed") from exc
        else:
            on_settled(out_facts)
    if entry.phase == L.BOOKED and (host := getattr(getattr(memo, "port", None), "host", None)):
        from .telemetry_channel import settled
        settled(host, entry.job, out_facts)
    return Finish("round" if entry.phase == L.BOOKED else "uncredited", out_facts)


def claim_dynamic_reward(run, now):
    """Pick a verified free dynamic-reward card first, then confirm only once the green tick & button light up."""
    from .dynamic_reward_picker import claim_dynamic_reward as _claim
    return _claim(run, now)


def decline_triple_offer(run, now):
    """Record result values on the X3 overlay; wait during fade; dismiss cleanly or bounded-back."""
    from .weekend_pages import triple_offer_decision

    if run.race and not native_solo(run):
        if run.race.phase != L.FINISHED and run.streak < 2 and not complete_result_probe(now):
            return Wait("confirm_result")
        for k, v in now.facts.items():
            if k in ("coins_earned", "finish_rank", "race_time") and v is not None:
                if k != "coins_earned" or "coins_earned" not in run.memo.result:
                    run.memo.result[k] = v
        run.saw(L.FINISHED)
    return triple_offer_decision(run, now)


def claim_weekend_reward_card(run, now):
    """Claim or continue a verified free post-race Weekend/Series reward card."""
    controls = now.read.controls if now.read is not None else {}
    if "领取" in controls:
        return Press("领取", Effect.CONTINUE)
    if "继续" in controls:
        return Press("继续", Effect.CONTINUE)
    return Wait("reward_card_settling")


RESULTS = dict(standings=result("继续", Effect.CONTINUE), rewards=result("继续", Effect.CONTINUE),
               offer=result("错失机会", Effect.DISMISS, overwrite_coins=False), triple_offer=decline_triple_offer,
               receipt=press("继续", Effect.CONTINUE), promotion=press("领取", Effect.CONTINUE),
               weekend_reward_card=claim_weekend_reward_card, dynamic_reward=claim_dynamic_reward)
BUSY = dict(race=busy, matching=busy, loading=busy)
MENUS = ("home", "hub", "lobby", "series", "garage", "detail")
SETTLE_EFFECTS = F({Effect.CONTINUE, Effect.DISMISS, Effect.BACK})
_POST_RACE = ("standings", "rewards", "triple_offer", "offer")
_INTRO = ("lobby", "series")

STATES = {s.name: s for s in (
    replace(resume_trial(make_navigate_state("approach", F(_INTRO), on_target=at_introduction,
        extra_on=dict(RESULTS, hub=at_hub, lobby=at_introduction, series=at_introduction, detail=press("返回", Effect.BACK)),
        pages=(*MENUS, "menu"), waits=F({"reveal", "matching", "loading", "race"}), exits=F({"lobby"}),
        extra_effects=SETTLE_EFFECTS,
    )), probe_pages=("hub",), next_probes={"hub": _INTRO, "garage": _INTRO}),
    State("lobby", frames=1, poll=.20, single_frame_transition=True, probe_pages=_INTRO,
          next_probes={"lobby": ("lobby", "garage"), "detail": ("garage",)},
          on=dict(lobby=at_lobby, series=at_lobby, garage=at_lobby,
                  detail=press("返回", Effect.BACK), menu=at_lobby_menu, home=at_lobby_menu),
          exits=F({"choose", "approach"}), effects=F({Effect.OPEN, Effect.BACK}), budget=Budget(45, inputs=6),
          exhausted=Fail(Fault.TRANSIENT, "lobby_unreadable")),
    State("choose", run=choose, exits=F({"launch", "approach"})),
    State("launch", on=dict(detail=stable_start(at_detail)), exits=F({"matching"}), effects=F({Effect.START_RACE, Effect.BACK}),
          budget=Budget(25, inputs=1), exhausted=Fail(Fault.TRANSIENT, "start_not_ready")),
    State("matching", on=dict(matching=accepted(), loading=loaded("drive"), race=loaded("drive"),
                              server_error=refused),
          waits=F({"menu", *MENUS}), exits=F({"drive", "refused", "reconcile"}), effects=F({Effect.DISMISS}),
          budget=Budget(150), exhausted=Go("reconcile"), poll=.25),
    State("refused", on=dict(server_error=dismiss_server_error,
                             **{p: lambda run, now: Fail(Fault.REFUSED, "match_refused") for p in (*MENUS, "menu")}),
          effects=F({Effect.DISMISS}), budget=Budget(30), exhausted=Fail(Fault.REFUSED, "match_refused")),
    State("drive", run=drive, exits=F({"settle", "reconcile"})),
    State("settle", on=dict(RESULTS, **BUSY, **{p: returned for p in (*MENUS, "menu")}), waits=F({"reveal"}),
          exits=F({"reconcile"}), effects=SETTLE_EFFECTS,
          frames=1, poll=.20, single_frame_transition=True, probe_pages=_POST_RACE,
          next_probes={"standings": _POST_RACE[1:], "rewards": _POST_RACE[2:], "triple_offer": (), "offer": ()},
          budget=Budget(240, inputs=16), exhausted=Go("reconcile")),
    State("reconcile", on=dict(matching=accepted("matching"), loading=loaded("drive"), race=loaded("drive"),
                               reveal=go("settle"),
                               **{p: go("settle") for p in RESULTS}, **{p: returned for p in (*MENUS, "menu")}),
          exits=F({"matching", "drive", "settle"}), budget=Budget(90),
          exhausted=Fail(Fault.START_UNKNOWN, "no_evidence_of_a_race"), frames=4),
)}

def dismiss_purchase(run, now):
    if "X" not in now.read.controls:
        return Wait("verify_purchase_close") if run.streak < 3 else Fail(Fault.SPENDING, "purchase_close_missing")
    return Wait("pass_toast") if now.facts.get("toast") else Press("X", Effect.DISMISS)


def dismiss_league_change(run, now):
    """A paid confirmation can replace the rank dialog as the lobby arrives during OCR."""
    if run.last_press and now.obs.at - run.last_press[1] < 1.5:
        return Wait("league_transition")
    return Press("确定", Effect.DISMISS)


INTERRUPTS = dict(
    notice=Interrupt(handle_notice, limit=6),
    purchase=Interrupt(dismiss_purchase, limit=6),
    league_change=Interrupt(dismiss_league_change, frames=3),
    connection_error=Interrupt(press("重试", Effect.DISMISS), limit=6),
    server_error=Interrupt(refused, exits=F({"refused"}), frames=3),
    pause=Interrupt(press("继续比赛", Effect.DISMISS)),
    conflict=Interrupt(lambda run, now: Fail(Fault.SESSION, "account_in_use"), effects=F()),
)

MULTIPLAYER = Chart("multiplayer", "approach", STATES, INTERRUPTS, reconcile="reconcile", taken="conflict")
TRIAL_CHART = replace(MULTIPLAYER, relocations=4, visits=5)  # Four returns plus the final garage survey.
_RULES = {CLASSIC: "classic", Event.WEEKEND.value: "weekend"}


class MultiplayerJob:
    """Keep a session-local time budget across fresh rounds, without changing the start ledger."""

    def __init__(self, gateway: Gateway, clock, port: MultiplayerPort, goal: Goal = Goal(), *, name="classic",
                 series=CLASSIC, preview=False, protect=True, before_launch=None, on_settled=None,
                 require_post_lobby=False, intent=None, journal=lambda event, **fields: None,
                 task_slice_minutes=None):
        from .mode_plugin import ActionIntent

        self.name, self.port, self.goal, self.series, self.preview = name, port, goal, series, preview
        self.before_launch, self.on_settled, self.require_post_lobby = before_launch, on_settled, require_post_lobby
        self.guard = _RULES.get(series, "trial") if protect and not preview else None
        self.rounds_settled = 0
        self.slice_started = clock.monotonic() if clock is not None else None
        self.task_slice_minutes = task_slice_minutes
        eff_intent = ActionIntent("race_start") if intent is None else intent
        chart = TRIAL_CHART if series == Event.TRIAL.value else MULTIPLAYER
        self.engine = Engine(chart, gateway, clock, preview=preview, intent=eff_intent, journal=journal)

    def _slice_due(self):
        if (self.preview or self.rounds_settled < 1 or self.slice_started is None
                or self.series not in (CLASSIC, Event.TRIAL.value)):
            return False
        # The bridge attaches port.options after creating the job.
        minutes = self.task_slice_minutes
        for key in ("options", "selection_options"):
            options = getattr(self.port, key, None)
            if minutes is None and isinstance(options, Mapping):
                minutes = options.get("task_slice_minutes")
        if minutes is None:
            context = getattr(getattr(self.port, "host", None), "context", None)
            minutes = getattr(context, "task_slice_minutes", None)
        return (type(minutes) in (int, float) and 0 < minutes < float("inf")
                and not self.engine.ledger.in_flight
                and self.engine.clock.monotonic() - self.slice_started >= minutes * 60)

    def run(self) -> Outcome:
        # Let the campaign process the previous round (including a rating guard) first.
        if self._slice_due():
            return Outcome("finished", "goal", "done", facts=dict(reason="task_slice_reached",
                                                                  rounds_settled=self.rounds_settled))
        memo = Round(self.port, self.goal, self.guard, self.series, self.preview, before_launch=self.before_launch,
                     on_settled=self.on_settled, require_post_lobby=self.require_post_lobby,
                     slice_due=self._slice_due)
        outcome = self.engine.run(self.name, memo)
        if outcome.kind == "finished" and outcome.result in ("round", "uncredited"):
            self.rounds_settled += 1
            if not outcome.facts.get("guard") and not outcome.facts.get("reason") and self._slice_due():
                # A bounded host may finish here without calling run() again. Preserve
                # the round result for its accounting, standings and strict-round checks.
                return replace(outcome, facts=dict(outcome.facts, reason="task_slice_reached"))
        return outcome
