"""Turn the newest ``queryDeviceDataOneDayPaging`` row into a ``pars``-shaped block.

Some firmwares (devcode 6416: Anern/Daxtromn 10.2, MiC 6.2 — issues #46, #103)
never publish PV2 in the live ``querySPDeviceLastData`` / ``queryDeviceParsEs``
responses, but the one-day history carries it as positional columns::

    dat.title = [{"title": "id"}, {"title": "Timestamp"},
                 {"title": "PV2 input voltage", "unit": "V"}, ...]
    dat.row   = [{"realtime": ..., "field": ["<id>", "2026-05-11 14:40:31", "377.4", ...]}, ...]

Rows come newest first, one per ~5 minutes. The block produced here has the same
``{"parameter": [{"par", "val", "unit"}]}`` shape as ``pars`` so the existing
``MATCH_FIELD_PAR`` seed candidates ("PV2 Input Voltage", "PV2 input power")
resolve against it unchanged.
"""
from __future__ import annotations

import re
from typing import Any

# Leading bookkeeping columns, not readings.
_SKIP_TITLES = frozenset({"id", "timestamp"})
_PLACEHOLDER_RE = re.compile(r"^\s*(-{2,}\s*)?$")


def history_row_block(dat: Any) -> dict[str, Any] | None:
    """Return ``{"parameter": [...], "ts": <row timestamp>}`` or ``None``.

    ``None`` when the response has no rows (e.g. just after the plant's local
    midnight) or an unexpected shape. Empty / ``--`` values are dropped, and a
    title that repeats (the cloud lists "Output Voltage" twice) keeps its first
    column only, so a name never resolves to the wrong one.
    """
    if not isinstance(dat, dict):
        return None
    titles = dat.get("title")
    rows = dat.get("row")
    if not isinstance(titles, list) or not isinstance(rows, list) or not rows:
        return None
    first = rows[0]
    fields = first.get("field") if isinstance(first, dict) else None
    if not isinstance(fields, list):
        return None

    timestamp: str | None = None
    seen: set[str] = set()
    parameters: list[dict[str, Any]] = []
    for idx, title_entry in enumerate(titles):
        if not isinstance(title_entry, dict) or idx >= len(fields):
            continue
        title = " ".join(str(title_entry.get("title") or "").split())
        if not title:
            continue
        key = title.casefold()
        if key == "timestamp":
            timestamp = str(fields[idx])
        if key in _SKIP_TITLES or key in seen:
            continue
        seen.add(key)
        value = fields[idx]
        if value is None or _PLACEHOLDER_RE.match(str(value)):
            continue
        item: dict[str, Any] = {"par": title, "val": str(value)}
        if title_entry.get("unit"):
            item["unit"] = title_entry["unit"]
        parameters.append(item)

    if not parameters:
        return None
    return {"parameter": parameters, "ts": timestamp}
