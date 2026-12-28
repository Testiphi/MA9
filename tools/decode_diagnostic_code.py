#!/usr/bin/env python3
"""Decoder & privacy verifier for compact clipboard diagnostic codes (`MA9D1:...`).

Decodes URL-safe base64 + RFC 1950 zlib payloads produced by Android `DiagnosticCodeCodec.kt`
with strict length cap (<= 3,800 chars), zip-bomb cap (<= 128 KB uncompressed), schema validation,
and forbidden personal/balance/secret field scanning.
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from typing import Any
import zlib

PREFIX = "MA9D1:"
MAX_CODE_CHARS = 3800
MAX_DECODED_BYTES = 128 * 1024

_FORBIDDEN_FIELD_RE = re.compile(
    r'"(?:(?:[a-z_]*)session(?:[a-z_]*)|serial|nickname|blue_tokens|coins|account|uid|words|frames|secret|webhook)"\s*:',
    re.IGNORECASE,
)


def decode_diagnostic_code(code: str) -> dict[str, Any]:
    """Decode and validate a `MA9D1:` clipboard diagnostic code."""
    if not isinstance(code, str):
        raise ValueError("diagnostic code must be a string")
    trimmed = code.strip()
    if not trimmed.startswith(PREFIX):
        raise ValueError(f"diagnostic code must start with {PREFIX!r}")
    if len(trimmed) > MAX_CODE_CHARS:
        raise ValueError(f"diagnostic code length {len(trimmed)} exceeds {MAX_CODE_CHARS}")
    body = trimmed[len(PREFIX):]
    if not body or not re.fullmatch(r"[A-Za-z0-9_\-]+", body):
        raise ValueError("diagnostic code contains illegal base64url characters")
    padded = body + "=" * ((4 - len(body) % 4) % 4)
    try:
        compressed = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception as exc:
        raise ValueError(f"invalid base64url payload: {exc}") from exc

    decomp = zlib.decompressobj()
    try:
        raw = decomp.decompress(compressed, MAX_DECODED_BYTES + 1)
        if len(raw) > MAX_DECODED_BYTES or decomp.unconsumed_tail:
            raise ValueError("diagnostic code uncompressed payload exceeds safety cap")
        raw += decomp.flush()
    except zlib.error as exc:
        raise ValueError(f"invalid zlib stream: {exc}") from exc

    text = raw.decode("utf-8")
    if _FORBIDDEN_FIELD_RE.search(text):
        raise ValueError("diagnostic code contains forbidden private/balance/secret field")
    doc = json.loads(text)
    if not isinstance(doc, dict) or doc.get("v") != 1:
        raise ValueError("unsupported diagnostic code schema version")
    if not isinstance(doc.get("summary"), str) or not isinstance(doc.get("journal"), list):
        raise ValueError("diagnostic code missing summary or journal list")
    return doc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Decode an MA9 compact diagnostic code (MA9D1:...).")
    parser.add_argument("code", nargs="?", help="MA9D1:... string (reads stdin if omitted).")
    args = parser.parse_args(argv)
    raw = args.code if args.code is not None else sys.stdin.read()
    doc = decode_diagnostic_code(raw)
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
