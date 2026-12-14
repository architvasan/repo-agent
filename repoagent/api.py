"""Read a package's ACTUAL callable surface out of its source at the pinned sha.

Why: a card's `capability` is one sentence, and a skill built from it tells an
agent what a package is FOR and nothing about how to call it. The chai-lab skill
said "SOTA model for biomolecular structure prediction" and never mentioned
`run_inference`, its FASTA input, its CIF output, or that constraints exist - so
an agent handed that skill still has to go read the repo, which is the whole
problem this corpus exists to remove.

Everything here is read from the tree at a specific sha and stamped with it. That
makes an API claim CHECKABLE, and it is a different thing from platform
verification: knowing `run_inference(fasta_file=...)` exists in the source says
nothing about whether the recipe runs on Aurora. The two are reported separately
and must never be conflated.
"""

from __future__ import annotations

import ast
import re

from . import gh, store

# Directories that are never the package itself.
SKIP_DIRS = ('test', 'tests', 'docs', 'doc', 'examples', 'example', 'benchmarks',
             'scripts', 'ci', '.github', 'notebooks', 'assets', 'data')
MAX_FILES = 8           # GitHub API calls per card; this is the budget knob
MAX_SIGNATURES = 40


def _is_public(name: str) -> bool:
    return bool(name) and not name.startswith('_')


def _sig(node) -> str:
    """A readable signature. Defaults are rendered as source, not evaluated."""
    a = node.args
    parts = []
    pos = list(a.posonlyargs) + list(a.args)
    defaults = list(a.defaults)
    pad = len(pos) - len(defaults)
    for i, arg in enumerate(pos):
        if arg.arg in ('self', 'cls'):
            continue
        s = arg.arg
        if arg.annotation is not None:
            try:
                s += ': ' + ast.unparse(arg.annotation)
            except Exception:
                pass
        if i >= pad:
            try:
                s += '=' + ast.unparse(defaults[i - pad])
            except Exception:
                s += '=...'
        parts.append(s)
    if a.vararg:
        parts.append('*' + a.vararg.arg)
    for i, arg in enumerate(a.kwonlyargs):
        s = arg.arg
        if arg.annotation is not None:
            try:
                s += ': ' + ast.unparse(arg.annotation)
            except Exception:
                pass
        d = a.kw_defaults[i] if i < len(a.kw_defaults) else None
        if d is not None:
            try:
                s += '=' + ast.unparse(d)
            except Exception:
                s += '=...'
        parts.append(s)
    if a.kwarg:
        parts.append('**' + a.kwarg.arg)
    out = f'{node.name}({", ".join(parts)})'
    if getattr(node, 'returns', None) is not None:
        try:
            out += ' -> ' + ast.unparse(node.returns)
        except Exception:
            pass
    return out


def _doc1(node) -> str | None:
    d = ast.get_docstring(node) or ''
    d = ' '.join(d.split())
    if not d:
        return None
    m = re.match(r'(.+?[.!?])(\s|$)', d)
    return (m.group(1) if m else d)[:220]


def _parse_module(path: str, text: str) -> dict:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {'path': path, 'error': 'did not parse'}
    funcs, classes, exported = [], [], []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_public(node.name):
            funcs.append({'signature': _sig(node), 'doc': _doc1(node)})
        elif isinstance(node, ast.ClassDef) and _is_public(node.name):
            methods = [_sig(b) for b in node.body
                       if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and _is_public(b.name)][:8]
            classes.append({'name': node.name, 'doc': _doc1(node), 'methods': methods})
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == '__all__':
                    try:
                        exported = [str(x) for x in ast.literal_eval(node.value)]
                    except Exception:
                        pass
    return {'path': path, 'functions': funcs, 'classes': classes,
            'exports': exported}


def _cli_entry_points(pyproject: str | None) -> list[str]:
    """[project.scripts] names -- what the package installs onto PATH."""
    if not pyproject:
        return []
    out = []
    block = re.search(r'\[project\.scripts\](.*?)(\n\[|\Z)', pyproject, re.S)
    if block:
        for line in block.group(1).splitlines():
            m = re.match(r'\s*([A-Za-z0-9_.\-]+)\s*=\s*["\']([^"\']+)["\']', line)
            if m:
                out.append(f'{m.group(1)}  ->  {m.group(2)}')
    return out


def _readme_examples(readme: str, limit: int = 3) -> list[str]:
    """Fenced code blocks that look like usage, shortest first: a README's own
    example is the most reliable statement of how the author expects it called."""
    # Match ANY language tag. Listing only a few means an unknown tag (```shell,
    # ```console) fails to open, the engine takes the CLOSING fence as an opener,
    # and the prose between blocks is captured as code.
    blocks = re.findall(r'```[A-Za-z0-9_+#.-]*[ \t]*\r?\n(.*?)```', readme or '', re.S)
    good = []
    for b in blocks:
        s = b.strip()
        if not (40 < len(s) < 1200):
            continue
        # BibTeX: READMEs put a citation in a fenced block and it looks like code.
        if re.match(r'\s*@[a-zA-Z]+\s*\{', s):
            continue
        # Must look like code, not a sentence that happens to contain a paren.
        code_lines = sum(1 for ln in s.splitlines()
                         if re.match(r'\s*(from |import |def |class |\$ |[a-zA-Z_][\w.]*\s*=|'
                                     r'[a-zA-Z_][\w.]*\(|python |pip |[a-z-]+ --?\w)', ln))
        if code_lines < max(1, len(s.splitlines()) // 3):
            continue
        # Install recipes already live on the card's platform entries; checking
        # only the FIRST line misses a block that opens with a comment.
        real = [ln for ln in s.splitlines() if ln.strip() and not ln.strip().startswith('#')]
        installish = sum(1 for ln in real
                         if re.match(r'\s*(pip |conda |mamba |git clone|module load|uv pip)', ln))
        if real and installish >= len(real) / 2:
            continue
        good.append(s)
    return sorted(good, key=len)[:limit]


def extract(cfg, card: dict, max_files: int = MAX_FILES) -> dict:
    """The callable surface at the card's pinned sha (or HEAD if unpinned)."""
    origin = card.get('origin') or ''
    if 'github.com/' not in origin:
        return {'error': 'not a github origin', 'origin': origin}
    repo = origin.split('github.com/', 1)[1].strip('/')
    ref = card.get('pinned_sha') or card.get('head_sha')
    if not ref:
        return {'error': 'no sha to read from; run `pin` first'}
    if not gh.available(cfg):
        return {'error': 'gh CLI not available'}

    try:
        tree = gh.list_tree(cfg, repo, ref)
    except Exception as e:                                  # noqa: BLE001
        return {'error': f'could not list tree: {type(e).__name__}: {e}'}
    pys = [p for p in tree if p.endswith('.py')
           and not any(part in SKIP_DIRS for part in p.split('/')[:-1])]

    # The package root: the shallowest dir holding an __init__.py.
    inits = sorted((p for p in pys if p.endswith('__init__.py')),
                   key=lambda p: (p.count('/'), len(p)))
    pkg = inits[0].rsplit('/', 1)[0] if inits else ''

    # Rank candidates: __init__ first (it defines the public surface), then
    # names that usually hold the entry point, then the shallowest.
    def rank(p: str) -> tuple:
        base = p.rsplit('/', 1)[-1]
        named = any(k in base for k in ('inference', 'main', 'api', 'run', 'cli',
                                        'predict', 'pipeline', 'model'))
        return (0 if base == '__init__.py' else 1, 0 if named else 1,
                p.count('/'), len(p))

    want = [p for p in pys if not pkg or p.startswith(pkg + '/') or p == pkg + '/__init__.py']
    want = sorted(want or pys, key=rank)[:max_files]

    modules, read = [], 0
    for path in want:
        text = gh.read_file(cfg, repo, path, ref)
        if text is None:
            continue
        read += 1
        parsed = _parse_module(path, text)
        if parsed.get('functions') or parsed.get('classes') or parsed.get('exports'):
            modules.append(parsed)

    pyproject = gh.read_file(cfg, repo, 'pyproject.toml', ref)
    readme = (card.get('docs') or {}).get('readme') or ''

    n_funcs = sum(len(m.get('functions') or []) for m in modules)
    n_classes = sum(len(m.get('classes') or []) for m in modules)
    return {
        'sha': ref,
        'package_root': pkg or '(flat)',
        'modules': modules,
        'cli': _cli_entry_points(pyproject),
        'examples': _readme_examples(readme),
        'files_read': read,
        'counts': {'functions': n_funcs, 'classes': n_classes},
        'read_from': 'github tree at the pinned sha',
    }


def rate_remaining(cfg) -> int | None:
    """GitHub core quota left, or None if it cannot be read."""
    try:
        import json as _json
        raw = gh._run(cfg, ['api', 'rate_limit'], timeout=30)
        return int(_json.loads(raw)['resources']['core']['remaining'])
    except Exception:                                        # noqa: BLE001
        return None


def refresh(cfg, keys=None, limit: int = 10, max_files: int = MAX_FILES,
            force: bool = False, min_rate: int = 150,
            progress=None) -> dict:
    """Extract and store for selected cards. Each call hits the GitHub API, so
    this is explicitly limited rather than run over the whole corpus."""
    corpus = store.read_cards(cfg)
    if keys:
        want = set(keys)
        corpus = [c for c in corpus if c['key'] in want]
    else:
        # Any card with a sha to read from. `extract` uses pinned_sha OR
        # head_sha, so selecting on pinned_sha alone silently skipped every card
        # that `pin` had resolved -- pin writes head_sha, deliberately, because a
        # pin means "claims were verified at this commit" and nothing has been.
        corpus = [c for c in corpus
                  if c.get('pinned_sha') or c.get('head_sha')]
    # Resumable: a card already extracted is skipped, so an interrupted bulk run
    # (rate limit, laptop asleep) continues instead of restarting and spending
    # the quota again on work already done.
    if not force:
        corpus = [c for c in corpus
                  if not ((c.get('api') or {}).get('sha'))]
    done, failed, skipped_rate = [], [], 0
    checked_at = 0
    for i, card in enumerate(corpus[:limit]):
        # Each card costs roughly max_files + 2 calls. Stop while there is still
        # headroom rather than dying mid-card and leaving a half-written corpus.
        if i - checked_at >= 25 or i == 0:
            left = rate_remaining(cfg)
            checked_at = i
            if left is not None and left < max(min_rate, max_files + 5):
                skipped_rate = len(corpus[:limit]) - i
                break
        if progress:
            progress(i, card)
        res = extract(cfg, card, max_files=max_files)
        if res.get('error'):
            failed.append({'key': card['key'], 'error': res['error']})
            continue
        store.upsert(cfg, [{'kind': card['kind'], 'origin': card['origin'],
                            'key': card['key'], 'api': res}])
        done.append({'key': card['key'], **res['counts'],
                     'cli': len(res['cli']), 'examples': len(res['examples'])})
    out = {'extracted': len(done), 'results': done, 'failed': failed,
           'rate_remaining': rate_remaining(cfg)}
    if skipped_rate:
        out['stopped_for_rate_limit'] = skipped_rate
        out['resume'] = 'rerun the same command once the quota resets'
    return out
