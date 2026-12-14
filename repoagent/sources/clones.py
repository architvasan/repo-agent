"""Seed from local checkouts - LOCAL truth: how to call it HERE.

Three gotchas this has to survive, all of which bit the exploration that mapped
the environment:

1. `~/Desktop/Code` is ITSELF a git repo, so `git -C <subdir> remote get-url
   origin` walks up and reports the parent's origin for every non-repo subdir -
   it falsely returned an origin for all 95. Every lookup here is gated on
   `rev-parse --show-toplevel` equalling the directory itself.
2. Clones nest. 6 of the non-repo dirs hide a checkout one level down, so a
   maxdepth-1 scan undercounts.
3. An origin-owner check alone mislabels at least 5 dirs: several are PERSONAL
   FORKS of an upstream (chai-lab, chroma_pvc, rhea, md4_torch, boltz_OLD), and
   `af2rave` is not a clone at all. Fork-vs-own needs GitHub, so it is resolved
   only with resolve_forks=True and otherwise left explicitly unknown.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from .. import cards, gh
from . import register


def _git(path: Path, *args: str, timeout: int = 20) -> str | None:
    try:
        r = subprocess.run(['git', '-C', str(path), *args], capture_output=True,
                           text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def is_own_repo_root(path: Path) -> bool:
    """True only when `path` is itself the toplevel - gotcha #1."""
    top = _git(path, 'rev-parse', '--show-toplevel')
    if not top:
        return False
    try:
        return Path(top).resolve() == path.resolve()
    except OSError:
        return False


def inspect(path: Path) -> dict | None:
    if not is_own_repo_root(path):
        return None
    origin = _git(path, 'remote', 'get-url', 'origin')
    head = _git(path, 'rev-parse', 'HEAD')
    branch = _git(path, 'branch', '--show-current') or None
    last = _git(path, 'log', '-1', '--date=short', '--format=%cd')
    dirty = _git(path, 'status', '--porcelain')
    info = {
        'path': str(path),
        'origin': cards.norm_origin(origin) if origin else None,
        'head_sha': head,
        'branch': branch,
        'last_commit': last,
        'dirty_files': len([x for x in (dirty or '').splitlines() if x.strip()]),
        'ahead_behind': None,
    }
    if branch:
        ab = _git(path, 'rev-list', '--left-right', '--count',
                  f'HEAD...origin/{branch}')
        if ab and '\t' in ab:
            a, b = ab.split('\t')[:2]
            info['ahead_behind'] = {'ahead': int(a), 'behind': int(b),
                                    'basis': 'local remote-tracking refs, not fetched'}
    return info


def scan(cfg, depth: int | None = None) -> dict:
    """Walk code_dirs and return {checkouts, no_repo_dirs}."""
    depth = depth or cfg.get('scan_depth', 2)
    checkouts, no_repo = [], []
    for root in cfg.code_dirs:
        root = Path(root)
        if not root.exists():
            continue
        for d in sorted(p for p in root.iterdir() if p.is_dir()
                        and not p.name.startswith('.')):
            info = inspect(d)
            if info:
                checkouts.append(info)
                continue
            nested = []
            if depth > 1:
                for sub in sorted(p for p in d.iterdir() if p.is_dir()
                                  and not p.name.startswith('.')):
                    ni = inspect(sub)
                    if ni:
                        nested.append(ni)
            if nested:
                checkouts.extend(nested)
            else:
                no_repo.append(str(d))
    return {'checkouts': checkouts, 'no_repo_dirs': no_repo}


def _skill_referenced(cfg, paths: list[str]) -> set[str]:
    """Which checkout paths a skill or ENVIRONMENTS.md points at - the first
    tiebreak for which duplicate checkout is canonical."""
    d = cfg.get('claude_skills_dir')
    if not d or not Path(d).exists():
        return set()
    blob = []
    for md in Path(d).rglob('*.md'):
        try:
            blob.append(md.read_text(errors='replace'))
        except OSError:
            continue
    text = '\n'.join(blob)
    return {p for p in paths if p in text}


@register('clones')
def fetch(cfg, resolve_forks: bool = False, depth: int | None = None, **_) -> list[dict]:
    """Local checkouts in code_dirs, deduped by origin with a canonical pick."""
    found = scan(cfg, depth)
    checkouts = [c for c in found['checkouts'] if c['origin']]

    by_origin: dict[str, list[dict]] = {}
    for c in checkouts:
        by_origin.setdefault(c['origin'], []).append(c)

    referenced = _skill_referenced(cfg, [c['path'] for c in checkouts])
    own = {o.lower() for o in cfg.get('own_owners') or []}
    out = []

    for origin, group in sorted(by_origin.items()):
        # canonical: referenced by a skill, else most recently committed
        ranked = sorted(
            group,
            key=lambda c: (c['path'] in referenced, c.get('last_commit') or ''),
            reverse=True)
        canon, others = ranked[0], ranked[1:]

        owner = origin.split('/')[1] if origin.count('/') >= 2 else ''
        klass = cards.CHECKOUT_FORK if owner.lower() in own else cards.CHECKOUT_UPSTREAM
        fork_parent = None
        if resolve_forks and gh.available(cfg) and origin.startswith('github.com/'):
            repo = origin.split('github.com/', 1)[1]
            try:
                meta = gh._json(cfg, ['api', f'repos/{repo}', '--jq',
                                      '{fork:.fork,parent:.parent.full_name}'])
                if meta:
                    fork_parent = meta.get('parent')
                    klass = (cards.CHECKOUT_FORK if meta.get('fork')
                             else cards.CHECKOUT_UPSTREAM)
            except gh.GhError:
                pass

        ab = canon.get('ahead_behind') or {}
        diverges = None
        if ab.get('ahead') or ab.get('behind'):
            diverges = (f"{ab.get('ahead', 0)} ahead / {ab.get('behind', 0)} behind "
                        f"origin/{canon.get('branch')} ({ab.get('basis')})")

        c = cards.new_card('git', origin, source='clones')
        c['local'] = {
            'canonical_path': canon['path'],
            'canonical_sha': canon['head_sha'],
            'canonical_branch': canon.get('branch'),
            'checkout_class': klass,
            'fork_parent': fork_parent,
            'diverges_from_upstream': diverges,
            'dirty_files': canon.get('dirty_files'),
            'other_checkouts': [
                {'path': o['path'], 'branch': o.get('branch'),
                 'head_sha': o.get('head_sha'), 'last_commit': o.get('last_commit'),
                 'ahead_behind': o.get('ahead_behind')}
                for o in others],
        }
        out.append(c)
    return out
