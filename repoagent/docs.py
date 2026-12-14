"""Docs ingestion: README + a docs/ tree walk.

Source selection follows the truth split (DESIGN.md). The LOCAL canonical
checkout is preferred when one exists, because it is what actually runs and
because reading it costs nothing; upstream at `tracks` is the fallback. Which one
was used is recorded, so a later reader can tell "what the project claims" from
"what is installed here".

AST-extracted signatures are v2. v1 records entry-point NAMES only, from cheap
structural cues - enough to seed the embedding without pretending to a precision
it has not earned.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import cards, gh

README_NAMES = ('README.md', 'README.rst', 'README.txt', 'README',
                'readme.md', 'Readme.md')
DOC_DIRS = ('docs/', 'doc/', 'documentation/')
DOC_EXT = ('.md', '.rst', '.txt')
MAX_DOC_FILES = 40
MAX_README_CHARS = 60000
MAX_DIGEST_CHARS = 1800


BADGE_RE = re.compile(r'!\[[^\]]*\]\([^)]*\)|\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)')
SKIP_HEAD = ('license', 'citation', 'cite', 'contributing', 'code of conduct',
             'acknowledg', 'changelog', 'contributors', 'badges', 'table of contents')


def digest(readme: str, limit: int = MAX_DIGEST_CHARS) -> str:
    """Headings + the first sentence under each, boilerplate dropped.

    The middle ground the design asks for: NOT the raw README (license text and
    CI badges dilute the vector and lose to a one-line match), but not the
    one-paragraph hook either - that hook is why a search for "weighted
    ensemble" missed deepdrivewe, whose README opens "Implementation of WESTPA
    using Colmena" and never names the method.
    """
    if not readme:
        return ''
    text = BADGE_RE.sub(' ', readme)
    out, cur_head = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r'^(#{1,4})\s+(.*)', line)
        if m:
            cur_head = re.sub(r'[`*_]', '', m.group(2)).strip()
            if cur_head and not cur_head.lower().startswith(SKIP_HEAD):
                out.append(cur_head)
            else:
                cur_head = None
            continue
        if cur_head is None and out:
            continue
        if line.startswith(('```', '|', '<', '>')) or re.match(r'^[-=]{3,}$', line):
            continue
        clean = re.sub(r'[`*_\[\]()]|https?://\S+', ' ', line)
        clean = re.sub(r'\s+', ' ', clean).strip()
        if len(clean) > 30:
            out.append(clean.split('. ')[0][:240])
            cur_head = None
        if sum(len(x) for x in out) > limit:
            break
    return '\n'.join(out)[:limit]


def _from_local(path: Path) -> dict | None:
    if not path or not Path(path).exists():
        return None
    root = Path(path)
    readme = None
    for n in README_NAMES:
        p = root / n
        if p.exists() and p.is_file():
            try:
                readme = p.read_text(errors='replace')[:MAX_README_CHARS]
            except OSError:
                readme = None
            break
    doc_paths = []
    for d in DOC_DIRS:
        dd = root / d
        if dd.exists() and dd.is_dir():
            for f in sorted(dd.rglob('*')):
                if f.is_file() and f.suffix.lower() in DOC_EXT:
                    doc_paths.append(str(f.relative_to(root)))
                if len(doc_paths) >= MAX_DOC_FILES:
                    break
    return {'readme': readme, 'doc_paths': doc_paths, 'origin_of_docs': 'local',
            'local_path': str(root), 'fetched': cards.today()}


def _from_github(cfg, repo: str, ref: str | None) -> dict | None:
    if not gh.available(cfg):
        return None
    readme = None
    for n in README_NAMES:
        readme = gh.read_file(cfg, repo, n, ref)
        if readme:
            readme = readme[:MAX_README_CHARS]
            break
    doc_paths = []
    if ref:
        tree = gh.list_tree(cfg, repo, ref)
        for p in tree:
            if p.lower().startswith(DOC_DIRS) and p.lower().endswith(DOC_EXT):
                doc_paths.append(p)
            if len(doc_paths) >= MAX_DOC_FILES:
                break
    return {'readme': readme, 'doc_paths': doc_paths, 'origin_of_docs': 'upstream',
            'readme_sha': ref, 'fetched': cards.today()}


def _entry_point_names(card: dict, readme: str) -> list[str]:
    """Cheap structural cues only. v1 claims names, not signatures."""
    names: list[str] = []
    local = (card.get('local') or {}).get('canonical_path')
    if local and Path(local).exists():
        root = Path(local)
        for cand in ('pyproject.toml', 'setup.py', 'setup.cfg'):
            f = root / cand
            if not f.exists():
                continue
            try:
                txt = f.read_text(errors='replace')
            except OSError:
                continue
            names += re.findall(r'^\s*([\w\-\.]+)\s*=\s*["\']?[\w\.]+:[\w\.]+',
                                txt, re.M)
        for sub in ('', 'src'):
            base = root / sub if sub else root
            if base.exists() and base.is_dir():
                for pkg in sorted(p for p in base.iterdir()
                                  if p.is_dir() and (p / '__init__.py').exists()):
                    names.append(pkg.name)
    for m in re.findall(r'```(?:bash|sh|console)?\n([^`]{0,400})```', readme or ''):
        for line in m.splitlines():
            line = line.strip().lstrip('$ ').strip()
            tok = line.split()[0] if line.split() else ''
            if tok and re.fullmatch(r'[a-z][\w\-\.]{2,}', tok) and tok not in (
                    'cd', 'git', 'pip', 'conda', 'export', 'echo', 'sudo', 'curl',
                    'wget', 'mkdir', 'source', 'bash', 'make', 'docker', 'module',
                    'python', 'python3', 'pytest', 'tox', 'pre-commit', 'nohup',
                    'sbatch', 'srun', 'mpiexec', 'mpirun', 'qsub', 'qstat', 'cat',
                    'ls', 'cp', 'mv', 'rm', 'tar', 'unzip', 'h5ls', 'jupyter',
                    'apt', 'apt-get', 'brew', 'nvidia-smi', 'time', 'env', 'set',
                    'which', 'chmod', 'ssh', 'scp', 'rsync', 'uv', 'poetry',
                    'virtualenv', 'npm', 'node', 'cargo', 'cmake', 'ninja'):
                names.append(tok)
    seen, out = set(), []
    for n in names:
        if n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out[:25]


def ingest(cfg, card: dict, prefer: str = 'local') -> dict:
    """Fill card['docs'] and entry_points. Does not write - caller upserts."""
    card = dict(card)
    local_path = (card.get('local') or {}).get('canonical_path')
    origin = card.get('origin') or ''
    repo = origin.split('github.com/', 1)[1] if origin.startswith('github.com/') else None
    ref = card.get('pinned_sha') or card.get('head_sha') or card.get('tracks')

    got = None
    order = ('local', 'upstream') if prefer == 'local' else ('upstream', 'local')
    for which in order:
        if got and got.get('readme'):
            break
        if which == 'local' and local_path:
            got = _from_local(Path(local_path)) or got
        elif which == 'upstream' and repo:
            got = _from_github(cfg, repo, ref) or got

    if not got:
        return card
    docs = dict(card.get('docs') or {})
    docs.update({k: v for k, v in got.items() if v not in (None, '', [])})
    card['docs'] = docs

    readme = docs.get('readme') or ''
    docs['digest'] = digest(readme)
    card['docs'] = docs
    if not card.get('capability'):
        card['capability'] = cards.hook({'docs': docs}) or card.get('capability', '')
    eps = _entry_point_names(card, readme)
    if eps:
        merged = list(dict.fromkeys((card.get('entry_points') or []) + eps))
        card['entry_points'] = merged[:25]
    return card
