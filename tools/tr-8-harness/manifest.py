"""
manifest.csv I/O. One row per *set* (capture-guide §3); the harness expands `hits`.

Columns: set_id, voice, role, hits, tune, attack, decay, tone, snappy, level, accent, notes
Empty cells mean the knob doesn't exist for that voice. capture_set echoes the EXACT CCs it
sent into `notes` (state-machine §5.7), which is more precise than a clock-position token.
"""

from __future__ import annotations

import csv
from pathlib import Path

from .maps import MANIFEST_COLUMNS


def read_manifest(path: str | Path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    with p.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    # normalise: ensure all expected keys present
    for r in rows:
        for c in MANIFEST_COLUMNS:
            r.setdefault(c, "")
    return rows


def normalize_row(row: dict) -> dict:
    """Coerce a manifest row to the canonical column set, stringifying values."""
    out = {c: "" for c in MANIFEST_COLUMNS}
    for k, v in row.items():
        key = k.strip().lower()
        if key in out:
            out[key] = "" if v is None else str(v)
    return out


def upsert_row(path: str | Path, row: dict) -> None:
    """Insert or replace the row with matching set_id, preserving column order and others."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = read_manifest(p)
    row = normalize_row(row)
    by_id = {r["set_id"]: r for r in rows}
    if row["set_id"] in by_id:
        for r in rows:
            if r["set_id"] == row["set_id"]:
                r.update(row)
                break
    else:
        rows.append(row)
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(MANIFEST_COLUMNS), extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in MANIFEST_COLUMNS})
