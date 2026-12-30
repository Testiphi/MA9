#!/usr/bin/env python3
"""Offline CLI for MA9 pure-data route share codes (`MA9R1:<base64url>`).

Subcommands:
  bind-playbook  Bind a verified route to a literal event rule and optionally build a MA9P pack.
  extract List completed v3 training races or extract one recorded route without images or personal fields.
  encode  Encode a Strategy v2 track or Daily Loot route (from JSON or bundle) to `MA9R1:...`.
  decode  Verify and decode an `MA9R1:...` share code into canonical JSON.
  verify  Run fail-closed integrity, SHA-256, and strict pure-data schema verification.
  import  Verify and safely install a route share code into `<data_root>/route_overrides/`.
  toggle  Enable or disable one city/track without discarding its share code.
  inspect_actions / save_actions  Read or edit steps using the Android JSON selection.
  reset   One-click atomic removal of `<data_root>/route_overrides/` restoring builtin resources.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import types
import zipfile
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = REPO_ROOT / "agent"


def _load_route_share():
    """Import ``ma9_agent.engine.route_share`` cleanly even in bare Python 3.10 without maa/cv2."""
    agent_str = str(AGENT_DIR)
    if agent_str not in sys.path:
        sys.path.insert(0, agent_str)
    try:
        from ma9_agent.engine import route_share as rs
        return rs
    except ModuleNotFoundError:
        pkg = types.ModuleType("ma9_agent")
        pkg.__path__ = [str(AGENT_DIR / "ma9_agent")]  # type: ignore[attr-defined]
        sys.modules["ma9_agent"] = pkg
        from ma9_agent.engine import route_share as rs
        return rs


rs = _load_route_share()
from ma9_agent.resource_pack import refresh_route_overrides

# Share the exact same state migration and layer edits with the packaged Android adapter.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from android.app.src.main.python.ma9_companion import (
    import_route_share, inspect_actions, list_route_overrides, remove_route_override,
    save_actions, toggle_route_override,
)


def _read_code_input(code_arg: str | None, code_file: Path | None) -> str:
    if code_arg == "-" or (code_file is not None and str(code_file) == "-"):
        text = sys.stdin.read(rs.MAX_SHARE_CODE_CHARS + 1024)
        if not text.strip():
            raise ValueError("empty share code on stdin")
        return text.strip()
    if code_file is not None:
        path = Path(code_file)
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"share code file missing or symlink: {path}")
        if path.stat().st_size > rs.MAX_SHARE_CODE_CHARS + 1024:
            raise ValueError("share code file exceeds max allowed size")
        return path.read_text(encoding="utf-8").strip()
    if code_arg:
        return code_arg.strip()
    raise ValueError("provide a share code argument or --code-file")


def _encode_from_json_file(
    input_path: Path,
    *,
    kind: str = "auto",
    variant_key: str | None = None,
    title: str | None = None,
    author: str | None = None,
    summary: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    path = Path(input_path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"input JSON file missing or symlink: {path}")
    if path.stat().st_size > rs.MAX_PAYLOAD_BYTES * 4:
        raise ValueError("input JSON file exceeds max route payload size")
    from ma9_agent.engine.route_share_schema import no_duplicate_keys, reject_json_constant
    doc = json.loads(
        path.read_text(encoding="utf-8"),
        object_pairs_hook=no_duplicate_keys,
        parse_constant=reject_json_constant,
    )
    if not isinstance(doc, dict):
        raise ValueError("input JSON root must be an object")
    if doc.get("format") == rs.SHARE_FORMAT:
        if kind != "auto" and doc.get("kind") != kind:
            raise ValueError(f"input kind {doc.get('kind')!r} does not match --kind {kind!r}")
        extra_meta = {
            k: v
            for k, v in (("title", title), ("author", author), ("summary", summary), ("created_at", created_at))
            if v is not None
        }
        if extra_meta:
            merged_meta = dict(doc.get("meta") or {})
            merged_meta.update(extra_meta)
            doc = {**doc, "meta": merged_meta}
        payload = rs.validate_route_share_payload(doc)
    else:
        resolved_kind = kind
        if resolved_kind == "auto":
            acts = doc.get("actions")
            is_loot = (
                variant_key is not None
                or "route_id" in doc
                or (isinstance(acts, list) and bool(acts) and isinstance(acts[0], dict) and "op" in acts[0])
            )
            resolved_kind = rs.KIND_DAILY_LOOT if is_loot else rs.KIND_STRATEGY_V2
        if resolved_kind == rs.KIND_DAILY_LOOT:
            payload = rs.build_loot_share_payload(
                doc, variant_key=variant_key, title=title, author=author, summary=summary, created_at=created_at
            )
        elif resolved_kind == rs.KIND_STRATEGY_V2:
            payload = rs.build_strategy_share_payload(
                doc, title=title, author=author, summary=summary, created_at=created_at
            )
        else:
            raise ValueError(f"unsupported kind: {resolved_kind!r}")
    code = rs.encode_share_code(payload)
    decoded = rs.decode_share_code(code)
    return {"ok": True, "code": code, "source_path": str(path.resolve()), **decoded.summary_dict()}


def _print_summary(data: Mapping[str, Any], *, as_json: bool, title: str) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(f"=== {title} ===")
    for key, val in data.items():
        if isinstance(val, (dict, list)):
            print(f"  {key}: {json.dumps(val, ensure_ascii=False)}")
        else:
            print(f"  {key}: {val}")


def _add_code_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("code", nargs="?", help="MA9R1:<base64url> share code (or '-' for stdin)")
    subparser.add_argument("--code-file", type=Path, help="Read share code from a UTF-8 text file")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="route_share.py",
        description="Encode, decode, verify, import, and reset MA9 pure-data route share codes (MA9R1).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    bind = sub.add_parser("bind-playbook", help="Bind a verified route to an event")
    bind.add_argument("code")
    bind.add_argument("--root", type=Path, default=REPO_ROOT)
    bind.add_argument("--id", required=True)
    bind.add_argument("--mode", required=True)
    bind.add_argument("--match", required=True, nargs="+", help="Literal tokens, separated by spaces or commas")
    bind.add_argument("--cars", help="Comma-separated priority titles")
    bind.add_argument("--route-car")
    for field in ("stage", "min-score", "min-rating", "max-rating"):
        bind.add_argument("--" + field, type=int)
    bind.add_argument("--build-pack", action="store_true")
    bind.add_argument("--out-dir", type=Path)
    bind.add_argument("--json", action="store_true", dest="as_json")

    p_tape = sub.add_parser("extract", help="List or extract routes from an offline MA9 v3 training batch")
    p_tape.add_argument("--tape", type=Path, required=True, help="Local v3 batch ZIP")
    select = p_tape.add_mutually_exclusive_group(required=True)
    select.add_argument("--list", action="store_true", help="Print an anonymous JSON index without codes")
    select.add_argument("--race", type=int, help="Race number from the index, starting at 1")
    p_tape.add_argument("--out", type=Path, help="Create a new code file for one selected race")
    p_tape.add_argument("--json", action="store_true", dest="as_json", help="Print a JSON result")

    p_enc = sub.add_parser("encode", help="Encode a Strategy v2 or Daily Loot route into MA9R1:<base64url>")
    p_enc.add_argument("--input", type=Path, help="Standalone route JSON file (TrackStrategyV2, Daily Loot, or share payload)")
    p_enc.add_argument("--kind", choices=("auto", rs.KIND_STRATEGY_V2, rs.KIND_DAILY_LOOT), default="auto")
    p_enc.add_argument("--event-id", type=int, help="Track event_id (for bundle export)")
    p_enc.add_argument("--city", help="Track city name (for bundle export)")
    p_enc.add_argument("--track", help="Track name (for bundle export)")
    p_enc.add_argument("--variant", dest="variant_key", help="Daily Loot variant key (e.g. ktm_1738)")
    p_enc.add_argument("--strategy-source", choices=("all", "gauntlet", "multiplayer"), default="all")
    p_enc.add_argument("--bundle-root", type=Path, default=REPO_ROOT, help="Read-only MA9 bundle root")
    p_enc.add_argument("--data-root", type=Path, help="Optional data_root to export active override routes")
    p_enc.add_argument("--title", help="Optional route title metadata")
    p_enc.add_argument("--author", help="Optional author metadata")
    p_enc.add_argument("--summary", help="Optional summary metadata")
    p_enc.add_argument("--created-at", help="Optional fixed timestamp metadata")
    p_enc.add_argument("--out", type=Path, help="Write encoded share code to file")
    p_enc.add_argument("--json", action="store_true", dest="as_json", help="Print JSON summary")

    p_dec = sub.add_parser("decode", help="Verify and decode an MA9R1:<base64url> share code to JSON")
    _add_code_args(p_dec)
    p_dec.add_argument("--payload-only", action="store_true", help="Output only the canonical payload dict")
    p_dec.add_argument("--out", type=Path, help="Write decoded JSON to file")

    p_ver = sub.add_parser("verify", help="Verify share code integrity, SHA-256, and strict pure-data schema")
    _add_code_args(p_ver)
    p_ver.add_argument("--expected-sha256", help="Optional expected 64-hex SHA-256 digest of canonical payload")
    p_ver.add_argument("--expected-kind", choices=(rs.KIND_STRATEGY_V2, rs.KIND_DAILY_LOOT))
    p_ver.add_argument("--expected-event-id", type=int)
    p_ver.add_argument("--json", action="store_true", dest="as_json", help="Print JSON summary")

    p_imp = sub.add_parser("import", help="Verify and safely write route overrides into <data_root>/route_overrides/")
    _add_code_args(p_imp)
    p_imp.add_argument("--bundle-root", type=Path, default=REPO_ROOT, help="Read-only MA9 bundle root")
    p_imp.add_argument("--data-root", type=Path, default=REPO_ROOT, help="Writable data_root for route_overrides/")
    p_imp.add_argument("--target", choices=("auto", "all", "gauntlet", "multiplayer"), default="auto")
    p_imp.add_argument("--json", action="store_true", dest="as_json", help="Print JSON summary")

    for command in ("list", "remove", "toggle"):
        route = sub.add_parser(command, help=f"{command} local route overrides")
        route.add_argument("--data-root", type=Path, default=REPO_ROOT)
        route.add_argument("--json", action="store_true", dest="as_json")
        if command in ("remove", "toggle"):
            route.add_argument("--bundle-root", type=Path, default=REPO_ROOT)
            route.add_argument("--track-key", required=True, help="city/track")
        if command == "toggle":
            route.add_argument("--enabled", choices=("true", "false"), required=True)

    for command in ("inspect_actions", "save_actions"):
        edit = sub.add_parser(command, help="Read a JSON selection and return a JSON result")
        edit.add_argument("--selection", default="-", help="JSON object or '-' for stdin")
        edit.add_argument("--bundle-root", type=Path, default=REPO_ROOT)
        edit.add_argument("--data-root", type=Path, required=True)
        edit.set_defaults(as_json=True)

    p_rst = sub.add_parser("reset", help="Atomically clear <data_root>/route_overrides/ and restore rule-pack or builtin defaults")
    p_rst.add_argument("--data-root", type=Path, default=REPO_ROOT, help="Writable data_root containing route_overrides/")
    p_rst.add_argument("--json", action="store_true", dest="as_json", help="Print JSON summary")
    return parser


def _cmd_extract(args: argparse.Namespace) -> int:
    if __package__:
        from .tape_routes import Rejected, tape_routes
    else:
        from tape_routes import Rejected, tape_routes

    if args.list and args.out:
        raise ValueError("--out requires --race")
    try:
        result = tape_routes(args.tape, REPO_ROOT, args.race)
    except Rejected:
        raise
    except (OSError, ValueError, RuntimeError, EOFError, KeyError, zipfile.BadZipFile) as exc:
        raise ValueError("unreadable_batch") from exc
    if args.out:
        try:
            with args.out.open("x", encoding="utf-8") as stream:
                stream.write(result["code"] + "\n")
        except FileExistsError as exc:
            raise ValueError("output_exists") from exc
        except OSError as exc:
            raise ValueError("output_not_writable") from exc
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.list or args.as_json else result["code"])
    return 0


def _cmd_encode(args: argparse.Namespace) -> int:
    if args.input is not None:
        res = _encode_from_json_file(
            args.input,
            kind=args.kind,
            variant_key=args.variant_key,
            title=args.title,
            author=args.author,
            summary=args.summary,
            created_at=args.created_at,
        )
    else:
        resolved_kind = args.kind
        if resolved_kind == "auto":
            resolved_kind = rs.KIND_DAILY_LOOT if args.variant_key else rs.KIND_STRATEGY_V2
        if args.data_root:
            refresh_route_overrides(args.bundle_root, args.data_root)
        res = rs.export_route_share(
            args.bundle_root,
            kind=resolved_kind,
            data_root=args.data_root,
            event_id=args.event_id,
            city=args.city,
            track=args.track,
            variant_key=args.variant_key,
            strategy_source=args.strategy_source,
            title=args.title,
            author=args.author,
            summary=args.summary,
            created_at=args.created_at,
        )
    if args.out is not None:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(res["code"] + "\n", encoding="utf-8")
    if args.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(res["code"])
    return 0


def _cmd_decode(args: argparse.Namespace) -> int:
    code = _read_code_input(args.code, args.code_file)
    decoded = rs.decode_share_code(code)
    out = decoded.payload if args.payload_only else {**decoded.summary_dict(), "payload": decoded.payload}
    rendered = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out is not None:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    code = _read_code_input(args.code, args.code_file)
    res = rs.verify_share_code(code)
    if res["ok"]:
        if args.expected_sha256 and res["sha256"] != args.expected_sha256.strip().lower():
            res = {"ok": False, "error": f"sha256 mismatch: got {res['sha256']}"}
        elif args.expected_kind and res["kind"] != args.expected_kind:
            res = {"ok": False, "error": f"kind mismatch: got {res['kind']!r}"}
        elif args.expected_event_id is not None and res["event_id"] != args.expected_event_id:
            res = {"ok": False, "error": f"event_id mismatch: got {res['event_id']!r}"}
    _print_summary(res, as_json=args.as_json, title="MA9 Route Share Verify" + (" OK" if res["ok"] else " FAILED"))
    return 0 if res["ok"] else 1


def _cmd_import(args: argparse.Namespace) -> int:
    code = _read_code_input(args.code, args.code_file)
    res = import_route_share(code, args.bundle_root, args.data_root, target_bundle=args.target)
    _print_summary(res, as_json=args.as_json, title="MA9 Route Share Import OK")
    return 0


def _cmd_reset(args: argparse.Namespace) -> int:
    res = rs.reset_route_overrides(args.data_root)
    _print_summary(res, as_json=args.as_json, title="MA9 Route Overrides Reset OK")
    return 0


def _cmd_bind(args):
    from ma9_agent.engine.event_playbooks import bind_playbook_from_ma9r1
    result = bind_playbook_from_ma9r1(
        _read_code_input(args.code, None), repo_root=args.root, playbook_id=args.id, mode=args.mode,
        match=[v.strip() for group in args.match for v in group.split(",")], stage=args.stage,
        cars=[v.strip() for v in args.cars.split(",")] if args.cars is not None else None,
        min_score=args.min_score, route_car=args.route_car, min_rating=args.min_rating, max_rating=args.max_rating)
    if args.build_pack:
        if __package__:
            from .build_rule_pack import build_rule_pack
        else:
            from build_rule_pack import build_rule_pack
        result["pack"] = build_rule_pack(repo_root=args.root, out_dir=args.out_dir, archive_format="ma9p")
    _print_summary(result, as_json=args.as_json, title="Bound event route")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command in ("inspect_actions", "save_actions"):
            raw = sys.stdin.read(rs.MAX_PAYLOAD_BYTES * 4) if args.selection == "-" else args.selection
            edit = inspect_actions if args.command == "inspect_actions" else save_actions
            result = edit(args.bundle_root, args.data_root, json.loads(raw, object_pairs_hook=rs.no_duplicate_keys))
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.command in ("list", "remove", "toggle"):
            if args.command == "list":
                result = dict(ok=True, routes=list_route_overrides(args.data_root))
            elif args.command == "toggle":
                result = toggle_route_override(args.data_root, args.track_key, args.enabled == "true",
                                               bundle_root=args.bundle_root)
            else:
                result = remove_route_override(args.bundle_root, args.data_root, args.track_key)
            _print_summary(result, as_json=args.as_json, title=args.command)
            return 0
        handlers = {
            "bind-playbook": _cmd_bind,
            "extract": _cmd_extract,
            "encode": _cmd_encode,
            "decode": _cmd_decode,
            "verify": _cmd_verify,
            "import": _cmd_import,
            "reset": _cmd_reset,
        }
        return handlers[args.command](args)
    except Exception as exc:
        if getattr(args, "as_json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
