"""Harvest task phrasings from the skills that already wrap these repos.

This is what makes task->tool discovery work at all in v1. A README says
"Implementation of WESTPA"; an agent asks for "weighted ensemble" or "residence
time". Keyword search cannot bridge an acronym to its expansion, and the vector
path is optional. But the bridge already exists in the environment: the skill
descriptions under ~/.claude/skills say exactly what each tool is FOR, in the
words a task would use.

0 of 41 skills declare an upstream, so the skill->repo link is recovered by
precision-first name matching: the card's name must appear as a whole token in
the skill's name or description.
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import store
from . import register

GENERIC = {'python', 'python3', 'test', 'tests', 'complex', 'main', 'core', 'data',
           'utils', 'tools', 'scripts', 'example', 'examples', 'code', 'app',
           'server', 'client', 'api', 'docs', 'web', 'bia', 'rhea', 'forester',
           # ordinary words that happen to be repo names: 'apps' matched
           # computer-use, 'release' matched deepdrivewe-koff, 'fleet' matched
           # any description mentioning a GPU fleet.
           'apps', 'release', 'releases', 'fleet', 'build', 'run', 'agent',
           'agents', 'memory', 'graph', 'model', 'models', 'bench', 'suite',
           'common', 'base', 'dataset', 'datasets', 'notebook', 'notebooks'}


def _frontmatter(md: Path) -> dict:
    """Minimal YAML-subset reader - PyYAML is not importable in this python3."""
    try:
        text = md.read_text(errors='replace')
    except OSError:
        return {}
    if not text.startswith('---'):
        return {}
    end = text.find('\n---', 3)
    if end < 0:
        return {}
    out, key = {}, None
    for line in text[3:end].splitlines():
        m = re.match(r'^([A-Za-z_][\w-]*):\s*(.*)$', line)
        if m:
            key = m.group(1)
            out[key] = m.group(2).strip().strip('"\'')
        elif key and line.startswith((' ', '\t')) and out.get(key) is not None:
            out[key] = (str(out[key]) + ' ' + line.strip()).strip()
    return out


@register('skilldesc')
def fetch(cfg, skills_dir: str | Path | None = None, **_) -> list[dict]:
    """Task phrasings harvested from local SKILL.md descriptions."""
    d = Path(skills_dir) if skills_dir else cfg.get('claude_skills_dir')
    if not d or not Path(d).exists():
        return []
    corpus = store.read_cards(cfg)
    by_name: dict[str, list[dict]] = {}
    for c in corpus:
        n = (c.get('name') or '').lower()
        if len(n) > 3 and n not in GENERIC:
            for v in (n, n.replace('-', '_'), n.replace('_', '-')):
                by_name.setdefault(v, []).append(c)
            # Aliases are DECLARED, never derived. A name stem looks tempting -
            # it would link the `folding` skill's "Chai-1" to card `chai-lab` -
            # but stems are ordinary domain words, and deriving them put 24
            # skills on `binder_design_fastapis` (stem "binder") and 22 on
            # `protein_lig_sedd` (stem "protein"). So aliases come only from the
            # verified PINNED map, where the skill name is a stated fact.
            for alias in (c.get('aliases') or []):
                a = alias.lower()
                if len(a) > 3 and a not in GENERIC:
                    by_name.setdefault(a, []).append(c)

    updates: dict[str, dict] = {}
    for md in sorted(Path(d).rglob('SKILL.md')):
        fm = _frontmatter(md)
        sname = (fm.get('name') or md.parent.name).strip()
        desc = (fm.get('description') or '').strip()
        if not desc:
            continue
        hay = f'{sname} {desc}'.lower()
        tokens = set(re.findall(r'[a-z][a-z0-9_\-]{3,}', hay))
        for cname, matches in by_name.items():
            if cname not in tokens and not re.search(
                    r'(?<![a-z0-9])' + re.escape(cname) + r'(?![a-z0-9])', hay):
                continue
            for c in matches:
                u = updates.setdefault(c['key'], {
                    'kind': c['kind'], 'origin': c['origin'], 'key': c['key'],
                    'task_phrasings': list(c.get('task_phrasings') or []),
                    'wrapped_by_skills': list(c.get('wrapped_by_skills') or []),
                })
                phrase = desc[:400]
                if phrase not in u['task_phrasings']:
                    u['task_phrasings'].append(phrase)
                if sname not in u['wrapped_by_skills']:
                    u['wrapped_by_skills'].append(sname)
    return list(updates.values())
