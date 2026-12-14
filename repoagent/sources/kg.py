"""Seed from the Hermes KG's repo:: nodes.

code_web.py::link_paper_repos already harvested ~299 distinct
`repo::github.com/owner/name` nodes out of Europe PMC OA full texts, with live
liveness verification. That is paper->repo discovery done at scale; what it does
NOT carry is a sha, a docs pull, or any capability claim. So these seed as cards
with provenance and nothing else asserted - an origin plus the paper it came
from, waiting for `pin` and `docs` to make them usable.
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import cards
from . import register

PREFIX = 'repo::'


@register('kg')
def fetch(cfg, path: str | Path | None = None, limit: int | None = None, **_) -> list[dict]:
    """repo:: nodes from the Hermes triple store."""
    p = Path(path) if path else cfg.kg_triples
    if not p or not Path(p).exists():
        return []
    seen: dict[str, dict] = {}
    with open(p, errors='replace') as fh:
        for line in fh:
            line = line.strip()
            if not line or PREFIX not in line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            for side in ('tail', 'head'):
                node = rec.get(side) or ''
                if not node.startswith(PREFIX):
                    continue
                origin = cards.norm_origin(node[len(PREFIX):])
                if not origin or origin.count('/') < 2:
                    continue
                e = seen.setdefault(origin, {'papers': set(), 'relations': set(),
                                             'evidence': None})
                pid = rec.get('paper_id') or (rec.get('head') if side == 'tail' else None)
                if pid:
                    e['papers'].add(str(pid))
                if rec.get('relation'):
                    e['relations'].add(rec['relation'])
                if not e['evidence'] and rec.get('evidence'):
                    e['evidence'] = rec['evidence']

    out = []
    for origin, e in sorted(seen.items()):
        if limit and len(out) >= limit:
            break
        c = cards.new_card('git', origin, source='kg')
        papers = sorted(e['papers'])[:8]
        c['provenance'] = {
            'kg_relations': sorted(e['relations']),
            'papers': papers,
            'paper_count': len(e['papers']),
            'evidence': e['evidence'],
        }
        # No capability asserted: a repo URL scraped from a paper's full text is
        # provenance, not a claim about what the code does.
        c['task_phrasings'] = []
        out.append(c)
    return out
