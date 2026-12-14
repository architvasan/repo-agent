"""Append-only serve log - view #1 of the human surface.

What makes the corpus trustworthy: every serve records which card, at which sha,
with which warnings in force. Cheap because every serve already passes one
chokepoint.
"""
from __future__ import annotations

import fcntl
import json
from pathlib import Path

from . import cards


def path(cfg) -> Path:
    return cfg.corpus_dir / '_state' / 'usage.jsonl'


def record(cfg, *, task: str, card: dict | None, agent: str = 'unknown',
           how: str = '', served: bool = True, note: str = '') -> dict:
    p = path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        'at': cards.now(),
        'agent': agent,
        'task': task,
        'served': served,
        'how': how,
        'note': note,
        'key': (card or {}).get('key'),
        'origin': (card or {}).get('origin'),
        'sha_served': (card or {}).get('pinned_sha') or (card or {}).get('head_sha'),
        'drifted_at_serve': bool((card or {}).get('drifted')),
        'warnings_at_serve': cards.serve_warnings(card, cfg.get('drift_ttl_days', 7))
        if card else [],
    }
    with open(p, 'a') as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.write(json.dumps(entry, sort_keys=True) + '\n')
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    return entry


def read(cfg, limit: int = 200) -> list[dict]:
    p = path(cfg)
    if not p.exists():
        return []
    rows = []
    for line in p.read_text(errors='replace').splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows[-limit:][::-1]
