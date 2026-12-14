"""Thin `gh` wrapper. Upstream truth only: what the project CLAIMS.

Deliberately stateless per call, like phone-a-repo's repo_dive.py - but every
result lands in a card, which is the thing phone-a-repo never had. That cache is
what stops `verify` re-burning the code-search rate limit its own docs name as
the binding constraint.
"""
from __future__ import annotations

import json
import shutil
import subprocess


class GhError(RuntimeError):
    pass


def available(cfg) -> bool:
    return shutil.which(cfg.gh_bin) is not None


def _run(cfg, args: list[str], timeout: int = 60) -> str:
    if not available(cfg):
        raise GhError(f'{cfg.gh_bin} not on PATH')
    try:
        r = subprocess.run([cfg.gh_bin, *args], capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        raise GhError(f'gh timed out: {" ".join(args[:3])}')
    if r.returncode != 0:
        raise GhError((r.stderr or r.stdout or 'gh failed').strip()[:400])
    return r.stdout


def _json(cfg, args: list[str], timeout: int = 60):
    out = _run(cfg, args, timeout).strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError as e:
        raise GhError(f'gh returned non-JSON: {e}')


def pin(cfg, repo: str) -> dict:
    """Canonical name, default branch, HEAD sha, archived flag, rename.

    The rename catch matters: evolutionaryscale/esm -> Biohub/esm was found
    exactly this way, per set_upstream.py's docstring.
    """
    meta = _json(cfg, ['api', f'repos/{repo}'])
    canon = meta['full_name']
    branch = meta.get('default_branch') or 'main'
    sha = _run(cfg, ['api', f'repos/{canon}/branches/{branch}', '--jq',
                     '.commit.sha']).strip()
    return {
        'full_name': canon,
        'default_branch': branch,
        'head_sha': sha,
        'archived': bool(meta.get('archived')),
        'description': meta.get('description') or '',
        'license': ((meta.get('license') or {}) or {}).get('spdx_id'),
        'stars': meta.get('stargazers_count'),
        'pushed_at': meta.get('pushed_at'),
        'renamed_from': repo if canon.lower() != repo.lower() else None,
    }


def head_sha(cfg, repo: str, branch: str | None = None) -> str:
    # `gh api --jq .default_branch` prints a BARE string, not JSON, so this must
    # use _run and not _json (openmm/openmm, default branch `master`, exposed it).
    b = branch or _run(cfg, ['api', f'repos/{repo}', '--jq', '.default_branch']).strip()
    return _run(cfg, ['api', f'repos/{repo}/branches/{b}', '--jq',
                      '.commit.sha']).strip()


def search_repos(cfg, terms: str, limit: int = 10) -> list[dict]:
    """Discovery. NOTE: gh search is AND-matched, so phone-a-repo's SKILL.md
    tells you to use ONE distinctive term; more terms is how you get a false
    negative. Callers should pass narrow queries."""
    rows = _json(cfg, ['search', 'repos', terms, '--limit', str(limit), '--json',
                       'fullName,description,stargazersCount,updatedAt,isArchived']) or []
    return [{
        'full_name': r.get('fullName'),
        'description': r.get('description') or '',
        'stars': r.get('stargazersCount'),
        'updated_at': r.get('updatedAt'),
        'archived': bool(r.get('isArchived')),
    } for r in rows]


def read_file(cfg, repo: str, path: str, ref: str | None = None) -> str | None:
    """One file at a pinned ref. Returns None when absent (not an error)."""
    import base64
    q = f'repos/{repo}/contents/{path}' + (f'?ref={ref}' if ref else '')
    try:
        content = _run(cfg, ['api', q, '--jq', '.content'])
    except GhError:
        return None
    try:
        return base64.b64decode(content.strip().replace('\n', '')).decode(
            'utf-8', errors='replace')
    except Exception:
        return None


def list_tree(cfg, repo: str, ref: str, prefix: str = '') -> list[str]:
    """Paths in the tree at a ref, optionally filtered by prefix."""
    # `gh api --jq` emits newline-separated BARE STRINGS, not JSON, so _json
    # raises and the paths vanish into an empty list. Same trap as head_sha's
    # `--jq .default_branch`. Use _run and split.
    try:
        raw = _run(cfg, ['api', f'repos/{repo}/git/trees/{ref}?recursive=1',
                         '--jq', '.tree[] | select(.type=="blob") | .path'],
                   timeout=90)
    except GhError:
        return []
    out = [line.strip() for line in (raw or '').splitlines() if line.strip()]
    return [p for p in out if not prefix or p.startswith(prefix)]


def verify_terms(cfg, repo: str, terms: list[str], ref: str | None = None) -> list[dict]:
    """Per-term PRESENT / NOT FOUND with permalink citations at the pinned sha.

    One code-search call per term - the expensive path, which is exactly why its
    result belongs in a card rather than being recomputed.
    """
    out = []
    for term in terms:
        if not term.strip():
            continue
        try:
            rows = _json(cfg, ['search', 'code', term, '--repo', repo, '--limit', '3',
                               '--json', 'path,repository'], timeout=90) or []
        except GhError as e:
            out.append({'claim': term, 'present': None, 'error': str(e),
                        'permalink': None})
            continue
        if rows:
            path = rows[0].get('path')
            link = (f'https://github.com/{repo}/blob/{ref}/{path}' if ref
                    else f'https://github.com/{repo}/blob/HEAD/{path}')
            out.append({'claim': term, 'present': True, 'permalink': link,
                        'path': path, 'sha': ref})
        else:
            out.append({'claim': term, 'present': False, 'permalink': None,
                        'sha': ref})
    return out
