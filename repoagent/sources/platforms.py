"""Harvest per-machine recipes from where that knowledge already lives.

Upstream READMEs never document Aurora, so the recipes are the user's own and are
scattered across ENVIRONMENTS.md, the aurora-* skills, and the *_pvc / *-xpu
forks. This seeds from all three. Everything it writes is marked UNVERIFIED -
only a job that actually ran on the machine may stamp verified_on, so harvesting
can never fake that (DESIGN.md -> Platform verification).

Capture-on-success - the loop that makes recipes accrete - is v2.
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import cards, store
from . import register

# Aurora conventions, as the aurora-jobs / aurora-multinode-fold skills state them.
AURORA_ENV = {
    'ZE_AFFINITY_MASK': '${PALS_LOCAL_RANKID:-0}',
}
AURORA_NOTES = (
    'Aurora has 6 Intel Data Center GPU Max (PVC) per node = 12 tiles. Bind one '
    'MPI rank per tile; `gpu_tile_compact.sh` or ZE_AFFINITY_MASK does the '
    'mapping. PyTorch device is `xpu`, not `cuda` - a CUDA device string fails '
    'here, which is the single most common port error for this machine.'
)
PVC_FORK_RE = re.compile(r'(_pvc|-pvc|-xpu|_xpu)$', re.I)


def _env_matrix(path: Path) -> list[dict]:
    """Rows of ENVIRONMENTS.md's per-tool matrix: skill | library | cmd | weights."""
    if not path or not Path(path).exists():
        return []
    rows = []
    for line in Path(path).read_text(errors='replace').splitlines():
        if not line.strip().startswith('|'):
            continue
        cells = [c.strip().strip('`') for c in line.strip().strip('|').split('|')]
        if len(cells) < 4 or cells[0].lower().startswith(('tool skill', '---')):
            continue
        if set(cells[0]) <= set('-: '):
            continue
        rows.append({'skills': [s.strip().strip('`/ ') for s in cells[0].split('/')],
                     'library': cells[1], 'create': cells[2], 'weights': cells[3]})
    return rows


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in re.findall(r'[A-Za-z][A-Za-z0-9_\-]{2,}', text or '')}


def _match_card(corpus: list[dict], row: dict) -> dict | None:
    """Match an ENVIRONMENTS row to a card: a GitHub URL in the row wins; else a
    library-name match against the card name."""
    blob = f"{row['library']} {row['create']}"
    for m in re.findall(r'github\.com/[\w.\-]+/[\w.\-]+', blob):
        key = f'git:{cards.norm_origin(m)}'
        for c in corpus:
            if c['key'] == key:
                return c
    names = {n.lower().replace('-', '_') for n in
             (_tokens(row['library']) | set(row['skills'])) if len(n) > 3}
    # Exact name equality beats containment across the WHOLE corpus, or the
    # OpenMM+AmberTools recipe lands on `openmm_workflow` instead of `openmm`.
    for exact in (True, False):
        for c in corpus:
            cn = (c.get('name') or '').lower().replace('-', '_')
            if not cn:
                continue
            for n in names:
                if (n == cn) if exact else (n in cn or cn in n):
                    return c
    return None


@register('platforms')
def fetch(cfg, env_file: str | Path | None = None, **_) -> list[dict]:
    """Per-machine install recipes harvested from ENVIRONMENTS.md and skills."""
    corpus = store.read_cards(cfg)
    out: list[dict] = []
    skills_dir = cfg.get('claude_skills_dir')
    envp = Path(env_file) if env_file else (
        Path(skills_dir) / 'ENVIRONMENTS.md' if skills_dir else None)

    # 1. ENVIRONMENTS.md -> a login-node build recipe, platform `local`.
    for row in _env_matrix(envp):
        c = _match_card(corpus, row)
        if not c:
            continue
        literal = [row['create']] if row['create'] and 'see its' not in row['create'] else []
        entry = cards.platform_entry(
            install_literal=literal,
            install=literal,
            notes=(f"Base library: {row['library']}. "
                   + (f"Weights to pre-cache: {row['weights']}. " if row['weights']
                      and 'none' not in row['weights'].lower() else '')
                   + 'Build on a login node - compute nodes are offline.'),
            source='harvest:ENVIRONMENTS.md',
        )
        out.append({'kind': c['kind'], 'origin': c['origin'], 'key': c['key'],
                    'platforms': {'local': entry},
                    'task_phrasings': list(dict.fromkeys(
                        (c.get('task_phrasings') or []) + row['skills']))})

    # 2. Cards EXPLICITLY referenced by the aurora-* skills.
    #    Earlier this tested every card name against the skills' full text, which
    #    put an Aurora recipe on `cmzmasek/python`, `hendrycks/test` and
    #    `ttrouill/complex` - repos whose names are ordinary words. A corpus weak
    #    agents trust cannot carry that, so matching is now precision-first:
    #    only explicit references (a GitHub URL, a pip target, an import) count,
    #    and they must equal a card name on a word boundary.
    aurora_named: set[str] = set()
    if skills_dir and Path(skills_dir).exists():
        blob = []
        for name in ('aurora-jobs', 'aurora-multinode-fold',
                     'plm-seed-diversification'):
            f = Path(skills_dir) / name / 'SKILL.md'
            if f.exists():
                blob.append(f.read_text(errors='replace'))
        text = ' '.join(blob)
        refs: set[str] = set()
        for m in re.findall(r'github\.com/[\w.\-]+/([\w.\-]+)', text):
            refs.add(m.lower().removesuffix('.git'))
        for m in re.findall(r'pip install(?:\s+-[\w-]+)*\s+([\w.\-\[\]]+)', text):
            refs.add(m.split('[')[0].lower())
        for m in re.findall(r'^\s*(?:import|from)\s+([\w_]+)', text, re.M):
            refs.add(m.lower())
        refs = {r for r in refs if len(r) > 3 and r not in {
            'python', 'python3', 'test', 'tests', 'complex', 'main', 'core',
            'utils', 'data', 'scripts', 'tools', 'example', 'examples'}}
        for c in corpus:
            n = (c.get('name') or '').lower()
            if n and (n in refs or n.replace('-', '_') in refs
                      or n.replace('_', '-') in refs):
                aurora_named.add(c['key'])

    for c in corpus:
        is_pvc = bool(PVC_FORK_RE.search(c.get('name') or ''))
        if c['key'] not in aurora_named and not is_pvc:
            continue
        entry = cards.platform_entry(
            env=dict(AURORA_ENV),
            notes=AURORA_NOTES,
            source=('harvest:name-is-a-pvc-fork' if is_pvc
                    else 'harvest:aurora-skills'),
        )
        if is_pvc:
            entry['fork'] = c.get('origin')
            entry['notes'] += (' This card IS the machine-specific fork; do not '
                               'substitute upstream on Aurora.')
        out.append({'kind': c['kind'], 'origin': c['origin'], 'key': c['key'],
                    'platforms': {'aurora': entry}})
    return out
