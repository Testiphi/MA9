"""Manage seasonal cards and optional literal playbooks in a source tree.

  python tools/manage_live_events.py list
  python tools/manage_live_events.py upsert --id june --category hunt --title 六月寻车 --keyword MACH --open-weekdays 6,7
  python tools/manage_live_events.py bind-route --id june --cars "Ford Mustang Mach-E1400" --code MA9R1:...
  python tools/manage_live_events.py disable --id june
  python tools/manage_live_events.py upsert --id june --enabled true

Pass --sync-playbook to synchronize cars and availability without a new route.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.engine import event_playbooks as books
from ma9_agent.engine.live_events import CARD_CATEGORIES, LIVE_EVENTS_REL, SeasonalCard, parse_live_events
from ma9_agent.engine.resource_pack import validate_resource_payload
from ma9_agent.engine.route_share import decode_share_code
from ma9_agent.engine.route_share_schema import no_duplicate_keys, reject_json_constant


def _boolean(text):
    if text.lower() not in ("true", "false"):
        raise argparse.ArgumentTypeError("expected true or false")
    return text.lower() == "true"


def _csv(text):
    return [item.strip() for item in text.split(",")] if text else []


def _parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ("list", "upsert", "disable", "bind-route"):
        p = sub.add_parser(cmd)
        p.add_argument("--root", type=Path, default=argparse.SUPPRESS)
        p.add_argument("--json", action="store_true", help="print JSON (default)")
        if cmd == "list":
            continue
        p.add_argument("--id", required=True)
        p.add_argument("--sync-playbook", action="store_true")
        if cmd == "disable":
            continue
        p.add_argument("--code", "--route-code", required=cmd == "bind-route")
        p.add_argument("--route-car")
        p.add_argument("--match", type=_csv, help="comma-separated literal title tokens")
        p.add_argument("--cars", "--priority-cars", dest="priority_cars", type=_csv)
        p.add_argument("--playbook-id")
        if cmd == "upsert":
            p.add_argument("--category", choices=CARD_CATEGORIES)
            for key in ("title", "subtitle", "event-key", "keyword", "start-at", "end-at"):
                p.add_argument("--" + key)
            for key in ("ticket-cost", "default-rounds", "stage"):
                p.add_argument("--" + key, type=int, help="use stage 0 to clear a pinned stage" if key == "stage" else None)
            p.add_argument("--open-weekdays", type=lambda s: list(map(int, _csv(s))))
            p.add_argument("--enabled", type=_boolean)
            p.add_argument("--stop-on-finite-done", type=_boolean)
    args = parser.parse_args(argv)
    args.root = args.root.resolve()
    return args


def _sync(doc, card, args):
    mode = {"hunt": "hunt", "condition": "daily_conditional", "special": "season_special"}.get(card["category"])
    if not mode:
        raise ValueError("playbook engine does not support this category")
    if card["category"] == "special" and card["event_key"] in ("rampage", "weekend_rampage"):
        mode = "weekend_rampage"
    key = card["playbook_id"]
    book = next((b for b in doc["playbooks"] if b["id"] == key), None)
    if book is None:
        if args.command == "disable":
            raise ValueError("unknown playbook")
        policy = dict(priority_cars=[], min_score=0, strict_priority=False, allow_fallback=True)
        book = dict(id=key, mode=mode, match={}, car_policy=policy, routes=[])
        doc["playbooks"].append(book)
    if book["mode"] != mode:
        raise ValueError("cannot change playbook mode")
    book["enabled"] = card["enabled"]
    if args.command == "disable":
        return
    match = book["match"]
    if args.match is not None or not match or getattr(args, "keyword", None) is not None:
        match["title_tokens"] = args.match if args.match is not None else [card["keyword"] or card["title"]]
    if card["stage"] is not None:
        match["stage"] = card["stage"]
    elif getattr(args, "stage", None) == 0:
        match.pop("stage", None)
    if args.priority_cars is not None or card["priority_cars"]:
        book["car_policy"]["priority_cars"] = card["priority_cars"]
    if args.code is not None:
        decoded = decode_share_code(args.code)
        fields = dict(city=decoded.city, track=decoded.track, event_id=decoded.event_id, car=args.route_car)
        route = dict(payload=decoded.payload, **{k: v for k, v in fields.items() if v is not None})
        routes = book["routes"]
        pos = next((i for i, r in enumerate(routes) if books._selector(r) == books._selector(route)), len(routes))
        routes[pos:pos+1] = [route]


def _replace(path, old, raw):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        tmp.write(raw)
    try:
        if (path.read_bytes() if path.exists() else None) != old:
            raise ValueError(f"concurrent edit: {path.name}")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def _run(args):
    path = args.root / LIVE_EVENTS_REL
    other = args.root / books.PLAYBOOKS_REL
    if any(p.is_symlink() or not p.resolve().is_relative_to(args.root) for p in (path, other)):
        raise ValueError("invalid source path")
    old = path.read_bytes()
    doc = json.loads(old, object_pairs_hook=no_duplicate_keys, parse_constant=reject_json_constant)
    parsed = parse_live_events(doc)
    cards = doc.setdefault("seasonal_cards", [])
    if args.command == "list":
        return cards
    index = next((i for i, c in enumerate(cards) if c["id"] == args.id), len(cards))
    if index == len(cards):
        if args.command != "upsert" or not args.category or not args.title:
            raise ValueError("new card requires upsert with --category and --title")
        card = asdict(SeasonalCard(args.id, args.category, args.title, event_key=args.category))
    else:
        card = asdict(parsed.seasonal_cards[index])
    card.update({k: v for k, v in vars(args).items() if k in card and v is not None})
    if getattr(args, "stage", None) == 0:
        card["stage"] = None
    if args.command == "disable":
        card["enabled"] = False
    sync = getattr(args, "code", None) is not None or args.sync_playbook
    if sync:
        card["playbook_id"] = card["playbook_id"] or args.id
    cards[index:index+1] = [card]
    raw = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
    validate_resource_payload(LIVE_EVENTS_REL, raw)
    if not sync:
        _replace(path, old, raw)
        return card
    prior = other.read_bytes() if other.exists() else None
    rules = (books.parse_resource(books.PLAYBOOKS_REL, prior) if prior is not None
             else dict(schema_version=1, playbooks=[]))
    _sync(rules, card, args)
    updated = (json.dumps(rules, ensure_ascii=False, indent=2) + "\n").encode()
    books.parse_resource(books.PLAYBOOKS_REL, updated)
    _replace(other, prior, updated)
    try:
        _replace(path, old, raw)
    except Exception:
        if prior is not None:
            _replace(other, updated, prior)
        elif other.read_bytes() == updated:
            other.unlink()
        raise
    return card


def main(argv=None):
    try:
        print(json.dumps(_run(_parse(argv)), ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
