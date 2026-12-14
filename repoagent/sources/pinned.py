"""Seed from _skillaxe/set_upstream.py::PINNED - 10 skill->repo@sha pairs.

These are the only pins in the environment that were ever actually verified
(VERIFIED = '2026-12-10', one repo_dive.py API call each). They never landed in a
skill file, which is why 0 of 41 skills declare an upstream. Parsing the dicts
out of the script is deliberate: the script is the record, and re-typing the shas
by hand is how a transcription error becomes a false citation.
"""
from __future__ import annotations

import ast
from pathlib import Path

from .. import cards
from . import register


def _literal_dicts(src: str) -> dict:
    """Pull PINNED / INTERNAL / UNRESOLVED out without importing the module."""
    tree = ast.parse(src)
    out: dict = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for t in node.targets:
            if isinstance(t, ast.Name) and t.id in ('PINNED', 'INTERNAL',
                                                    'UNRESOLVED', 'VERIFIED'):
                try:
                    out[t.id] = ast.literal_eval(node.value)
                except ValueError:
                    pass
    return out


@register('pinned')
def fetch(cfg, path: str | Path | None = None, **_) -> list[dict]:
    """Verified repo@sha pins from set_upstream.py."""
    p = Path(path) if path else cfg.skillaxe_set_upstream
    if not p or not Path(p).exists():
        return []
    data = _literal_dicts(Path(p).read_text(errors='replace'))
    verified = data.get('VERIFIED')
    out = []

    for skill, (repo, sha) in (data.get('PINNED') or {}).items():
        out.append(cards.new_card(
            'git', f'github.com/{repo}',
            capability='',
            pinned_sha=sha,
            pinned_verified=verified,
            tracks=None,   # discovered by `pin`; assuming 'main' 404s on repos
                           # whose default branch is master (openmm/openmm).
            task_phrasings=[skill.replace('-', ' ')],
            aliases=[skill],      # declared name for this tool, used to link
                                  # skills that say "Chai-1" to card chai-lab
            source='pinned',
        ))

    # UNRESOLVED carries honest failure notes. A card that records "could not be
    # confirmed public" is strictly better than silence: it stops an agent
    # inventing a plausible repo, which is the failure the pin list exists for.
    for skill, note in (data.get('UNRESOLVED') or {}).items():
        c = cards.new_card('git', '', name=skill, source='pinned')
        c['unresolved'] = note
        c['task_phrasings'] = [skill.replace('-', ' ')]
        out.append(c)
    return out
