"""Small, side-effect-free readers shared by MFA action entry points."""
from __future__ import annotations

import json


def action_object(raw, *, error="invalid event task"):
    """Refuse duplicate keys, including in nested objects. Never log the payload."""
    def unique(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError(error)
        return values

    def reject(_):
        raise ValueError(error)

    if raw is not None and not isinstance(raw, str):
        raise ValueError(error)
    obj = json.loads(raw or "{}", object_pairs_hook=unique, parse_constant=reject)
    if not isinstance(obj, dict):
        raise ValueError(error)
    return obj


def attachment(context, name, *, required=False, keys=None, error="invalid event option"):
    """Read one active node. A missing optional node supplies no permission."""
    read = getattr(context, "get_node_data", None)
    node = read(name) if read else None
    if node is None and not required:
        return {}
    values = node.get("attach", {}) if isinstance(node, dict) else None
    if not isinstance(values, dict) or keys is not None and set(values).difference(keys):
        raise ValueError(error)
    return values
