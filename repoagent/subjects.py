"""Subjects: the browsing axis, mirroring PaperAgent's one-shelf-per-subject library.

Deliberately NOT a retrieval vocabulary. The design settled on free-text capability
and task phrasings precisely so an agent never has to map a task into a controlled
list; subjects organise the shelves a human walks, and nothing in `retrieve` consults
them. Keeping the two apart is what lets the taxonomy change without invalidating
how anything is found.

Assignment has one hard rule: a subject a human set is never overwritten by the
classifier. `subject_source` records which it was. (The same ownership bug bit the
drift flags: a re-seed's schema default silently cleared four real findings.)
"""

from __future__ import annotations

import json
import pathlib
import re

from . import cards, store

UNSORTED = 'unsorted'


def _path(cfg) -> pathlib.Path:
    here = pathlib.Path(__file__).resolve().parent.parent
    explicit = (cfg or {}).get('subjects_file')
    if explicit:
        return pathlib.Path(explicit).expanduser()
    local = here / 'subjects.json'
    return local if local.is_file() else here / 'subjects.example.json'


def load(cfg) -> dict:
    p = _path(cfg)
    if not p.is_file():
        return {}
    try:
        return (json.loads(p.read_text()) or {}).get('subjects') or {}
    except json.JSONDecodeError as e:
        raise SystemExit(f'{p} is not valid JSON: {e}')


def add_subject(cfg, key: str, label: str | None = None,
                terms: list[str] | None = None,
                origins: list[str] | None = None) -> dict:
    """Let the user define their own shelf. Writes subjects.json, never the example."""
    if not re.fullmatch(r'[a-z][a-z0-9_]{1,40}', key):
        return {'error': f'{key!r} must be lower_snake_case, 2-41 chars'}
    if key == UNSORTED:
        return {'error': f'{UNSORTED!r} is reserved for cards nothing matched'}
    here = pathlib.Path(__file__).resolve().parent.parent
    p = here / 'subjects.json'
    doc = {}
    if p.is_file():
        doc = json.loads(p.read_text())
    elif (here / 'subjects.example.json').is_file():
        doc = json.loads((here / 'subjects.example.json').read_text())
    subs = doc.setdefault('subjects', {})
    if key in subs:
        return {'error': f'{key!r} already exists; edit {p} to change it'}
    subs[key] = {'label': label or key.replace('_', ' ').title(),
                 'terms': terms or [], 'origins': origins or []}
    p.write_text(json.dumps(doc, indent=2) + '\n')
    return {'added': key, 'file': str(p), 'subjects': len(subs),
            'next': 'repoagent subjects --classify   # to place cards into it'}


def _api_text(card: dict) -> str:
    """Module paths, callable names and docstrings read from the repo itself.

    278 cards carry little more than a name, which is why most of the corpus
    landed in `unsorted`. The extracted API is far better evidence: a package
    whose modules are `docking/`, `md/`, `topology.py` and whose functions say
    "minimize the solvated system" is a simulation tool no matter what it is
    called. Capped per field so one large package cannot dominate the text.
    """
    api = card.get('api') or {}
    if not api:
        return ''
    bits = [api.get('package_root') or '', ' '.join(api.get('cli') or [])]
    for m in (api.get('modules') or [])[:12]:
        bits.append(m.get('path') or '')
        for fn in (m.get('functions') or [])[:8]:
            bits.append(fn.get('signature') or '')
            bits.append((fn.get('doc') or '')[:120])
        for cl in (m.get('classes') or [])[:8]:
            bits.append(cl.get('signature') or cl.get('name') or '')
            bits.append((cl.get('doc') or '')[:120])
    bits.extend((api.get('examples') or [])[:6])
    return ' '.join(b for b in bits if b)


def _haystack(card: dict) -> str:
    d = card.get('docs') or {}
    return ' '.join([
        card.get('name') or '', card.get('origin') or '', cards.hook(card) or '',
        card.get('capability') or '', ' '.join(card.get('aliases') or []),
        ' '.join(card.get('task_phrasings') or []),
        (d.get('digest') or d.get('readme') or '')[:2000],
        _api_text(card)[:3000],
    ]).lower()


def classify(cfg, card: dict, subs: dict | None = None) -> dict:
    """Best subject for one card, with why. Origin beats terms: an exact repo
    match is stronger evidence than a keyword that may appear in any README."""
    subs = subs if subs is not None else load(cfg)
    origin = (card.get('origin') or '').lower()
    for key, spec in subs.items():
        for o in spec.get('origins') or []:
            if o.lower() in origin:
                    return {'subject': key, 'why': f'origin matches {o}', 'score': 99,
                        'confidence': 'origin'}
    best, hits = None, 0
    hay = _haystack(card)
    for key, spec in subs.items():
        n = sum(1 for term in (spec.get('terms') or [])
                if re.search(r'(?<![a-z0-9])' + re.escape(term.lower()) + r'(?![a-z0-9])', hay))
        if n > hits:
            best, hits = key, n
    if not best:
        return {'subject': UNSORTED, 'score': 0, 'confidence': 'none',
                'why': ('nothing matched' if len(hay) > 120 else
                        'too little text to classify on (name only); ingest docs first')}
    # One keyword is weak evidence: 'trajectory' put fpocket (a pocket finder) in
    # molecular_simulation. Weak assignments are kept but marked for review rather
    # than hidden behind a confident-looking shelf.
    return {'subject': best, 'why': f'{hits} term match(es)', 'score': hits,
            'confidence': 'weak' if hits < 2 else 'firm'}


def assign(cfg, keys=None, dry_run: bool = False, force: bool = False) -> dict:
    """Classify cards and write the result. Manual assignments are left alone
    unless `force`."""
    subs = load(cfg)
    if not subs:
        return {'error': f'no subjects defined; see {_path(cfg)}'}
    corpus = store.read_cards(cfg)
    if keys:
        want = set(keys)
        corpus = [c for c in corpus if c['key'] in want]
    updates, counts, skipped, thin, weak = [], {}, 0, 0, 0
    for c in corpus:
        if c.get('subject_source') == 'manual' and not force:
            skipped += 1
            counts[c.get('subject') or UNSORTED] = counts.get(c.get('subject') or UNSORTED, 0) + 1
            continue
        res = classify(cfg, c, subs)
        if res['subject'] == UNSORTED and 'too little text' in res['why']:
            thin += 1
        if res.get('confidence') == 'weak':
            weak += 1
        counts[res['subject']] = counts.get(res['subject'], 0) + 1
        if c.get('subject') != res['subject'] or c.get('subject_source') != 'auto':
            updates.append({'kind': c['kind'], 'origin': c['origin'], 'key': c['key'],
                            'subject': res['subject'], 'subject_source': 'auto',
                            'subject_why': res['why'],
                            'subject_confidence': res.get('confidence')})
    if updates and not dry_run:
        store.upsert(cfg, updates)
    return {'classified': len(corpus), 'changed': len(updates),
            'manual_left_alone': skipped, 'unsortable_no_text': thin,
            'weak_single_term': weak,
            'counts': dict(sorted(counts.items(), key=lambda kv: -kv[1])),
            'dry_run': dry_run}


def set_subject(cfg, key: str, subject: str) -> dict:
    """A human's call. Sticky: `assign` will not overwrite it."""
    subs = load(cfg)
    if subject != UNSORTED and subject not in subs:
        return {'error': f'unknown subject {subject!r}',
                'known': sorted(subs) + [UNSORTED],
                'hint': 'repoagent subjects --new <key> --label "<label>"'}
    card = store.get(cfg, key)
    if not card:
        return {'error': f'no card {key!r}'}
    store.upsert(cfg, [{'kind': card['kind'], 'origin': card['origin'], 'key': key,
                        'subject': subject, 'subject_source': 'manual',
                        'subject_why': 'set by the user'}])
    return {'key': key, 'subject': subject, 'source': 'manual',
            'note': 'classification will not overwrite this'}


def shelves(cfg) -> dict:
    """Subject -> cards, for the library view and the agent-facing listing."""
    subs = load(cfg)
    out = {k: {'label': v.get('label', k), 'cards': []} for k, v in subs.items()}
    out[UNSORTED] = {'label': 'Unsorted', 'cards': []}
    for c in store.read_cards(cfg):
        s = c.get('subject') or UNSORTED
        out.setdefault(s, {'label': s, 'cards': []})['cards'].append(c['key'])
    return out
