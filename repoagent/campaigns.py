"""Campaign-scoped skill export.

A campaign names the tools it is allowed to use. `emit` writes ONLY those as
skills, into a directory the campaign reads, plus a manifest recording exactly
what was handed over.

Verified-only by default. An agent handed an unverified recipe spends a queue
slot discovering it does not work, and today's sweep showed how often a
generated recipe is wrong: a campaign that quietly includes them is a campaign
that wastes allocation. Unverified members are therefore HELD BACK and listed,
with the recipe a human would need to supply to make them real. `--allow-unverified`
overrides, and the skill then says so in its own text -- never silently.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import cards, emit, store

DEFAULT_FILE = 'campaigns.json'
EXAMPLE_FILE = 'campaigns.example.json'


def _path(cfg, name: str = DEFAULT_FILE) -> Path:
    base = Path(cfg.get('_config_path') or '.').parent
    return base / name


def load(cfg) -> dict:
    p = _path(cfg)
    if p.exists():
        try:
            return json.loads(p.read_text())
        except json.JSONDecodeError as e:
            raise SystemExit(f'{p} is not valid JSON: {e}')
    ex = _path(cfg, EXAMPLE_FILE)
    if ex.exists():
        try:
            return json.loads(ex.read_text())
        except json.JSONDecodeError:
            pass
    return {}


def save(cfg, data: dict) -> Path:
    p = _path(cfg)
    p.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')
    return p


def add(cfg, name: str, destination: str, description: str = '',
        members: list[str] | None = None, subjects: list[str] | None = None,
        require_verified: bool = True) -> dict:
    data = load(cfg)
    if name in data:
        raise SystemExit(f'campaign {name!r} already exists; edit {_path(cfg)} or pick another name')
    data[name] = {'description': description, 'destination': destination,
                  'members': sorted(set(members or [])), 'subjects': sorted(set(subjects or [])),
                  'require_verified': require_verified,
                  'created': time.strftime('%Y-%m-%d')}
    save(cfg, data)
    return {'added': name, 'campaign': data[name], 'file': str(_path(cfg))}


def _verified_machines(card: dict) -> list[str]:
    """Machines where this tool is proven AND not recorded as failing.

    `blocked` used to be ignored here, so a card carrying BOTH a verified_on
    stamp and a block counted as verified and shipped in a verified-only pack.
    That is the exact failure this module exists to prevent, and it is not
    hypothetical: a tool whose block read "FALSE PASS HAZARD: `import mdgen`
    EXITS 0 BUT IMPORTS NOTHING" was emitted into a pack of proven tools,
    because an older environment probe had left a tier-2 stamp behind.

    A block is strictly newer information than the stamp it contradicts -- it is
    written when someone looks again and finds the tool does not work -- so the
    block wins. Clearing a stale stamp is a separate, deliberate act; silently
    treating a blocked tool as proven is never right.
    """
    out = []
    for m, p in (card.get('platforms') or {}).items():
        p = p or {}
        if not p.get('verified_on'):
            continue
        if p.get('blocked'):
            continue
        out.append(m)
    return sorted(out)


def blocked_but_stamped(card: dict) -> list[dict]:
    """Platforms claiming BOTH a run and a block: a contradiction worth surfacing.

    Reported rather than silently resolved, because a human should see that a
    card disagrees with itself and decide which half is wrong.
    """
    rows = []
    for m, p in (card.get('platforms') or {}).items():
        p = p or {}
        if p.get('verified_on') and p.get('blocked'):
            v = p['verified_on']
            rows.append({
                'machine': m,
                'tier': v.get('tier') if isinstance(v, dict) else None,
                'blocked': str(p['blocked'])[:200],
                'treated_as': 'NOT verified -- the block wins',
                'to_resolve': ('either clear the block (the tool works now) or '
                               'clear the stamp (it never did); leaving both is '
                               'what let a blocked tool ship as proven'),
            })
    return rows


def resolve(cfg, name: str, corpus: list[dict] | None = None) -> dict:
    """Which cards this campaign covers, split by whether they are proven."""
    data = load(cfg)
    if name not in data:
        raise SystemExit(f'no campaign {name!r}; known: {sorted(data) or "none"}')
    camp = data[name]
    corpus = corpus if corpus is not None else list(store.by_key(cfg).values())
    want_keys = set(camp.get('members') or [])
    want_subs = set(camp.get('subjects') or [])

    picked, missing = [], []
    for k in sorted(want_keys):
        hit = next((c for c in corpus if c.get('key') == k), None)
        (picked.append(hit) if hit else missing.append(k))
    if want_subs:
        for c in corpus:
            if c.get('subject') in want_subs and c not in picked:
                picked.append(c)

    verified, unverified = [], []
    for c in picked:
        (verified if _verified_machines(c) else unverified).append(c)
    return {'campaign': name, 'config': camp, 'verified': verified,
            'unverified': unverified, 'missing_keys': missing}


def _held_back_entry(card: dict) -> dict:
    """Why a tool was withheld, and what a human must supply to fix it."""
    aurora = ((card.get('platforms') or {}).get('aurora') or {})
    contradiction = blocked_but_stamped(card)
    if contradiction:
        # Say so loudly. This card claims both a successful run and a failure,
        # and before the filter was fixed the stamp won and the tool shipped as
        # proven. A reader needs to know the card disagrees with itself.
        why = ('CARD CONTRADICTS ITSELF: it records both a verified run and a '
               'block. Treated as NOT verified -- the block is newer '
               'information than the stamp it contradicts.')
        fix = ('resolve it: clear `blocked` if the tool works now, or clear the '
               'stale `verified_on` if it never did. Leaving both set is what '
               'let a blocked tool ship in a verified-only pack.')
        return {'key': card.get('key'), 'name': card.get('name'),
                'why_held_back': why, 'to_include_it': fix,
                'blocked': (aurora.get('blocked') or '')[:300] or None,
                'contradiction': contradiction}
    if aurora.get('blocked'):
        why = 'install is known to fail here'
        fix = ('read `blocked` on the card, correct the recipe, then '
               '`repoagent verify-platform <key> --machine aurora --tier 2`')
    elif aurora.get('install'):
        why = 'has a recipe, but no run has proven it'
        fix = ('`repoagent install-platform <key> --machine aurora` then '
               '`repoagent verify-platform <key> --machine aurora --tier 2`')
    else:
        why = 'no install recipe on this card at all'
        fix = ('add one: set platforms.aurora.install (and install_literal) on the '
               'card, then install-platform + verify-platform')
    return {'key': card.get('key'), 'name': card.get('name'),
            'why_held_back': why, 'to_include_it': fix,
            'blocked': (aurora.get('blocked') or '')[:300] or None}


def emit_campaign(cfg, name: str, allow_unverified: bool = False,
                  dry_run: bool = False) -> dict:
    res = resolve(cfg, name)
    camp = res['config']
    dest = Path(str(camp.get('destination') or '')).expanduser()
    if not str(dest):
        raise SystemExit(f'campaign {name!r} has no destination')

    require = camp.get('require_verified', True) and not allow_unverified
    send = list(res['verified']) + ([] if require else list(res['unverified']))
    held = [_held_back_entry(c) for c in (res['unverified'] if require else [])]

    corpus = list(store.by_key(cfg).values())
    written, lint = [], []
    if not dry_run:
        dest.mkdir(parents=True, exist_ok=True)
    for c in send:
        if dry_run:
            written.append(emit.skill_name(c, corpus))
            continue
        r = emit.write(cfg, c, out_dir=dest, corpus=corpus)
        written.append(r.get('path'))
        if r.get('lint_problems'):
            lint.append({'skill': r.get('skill'), 'problems': r['lint_problems']})

    manifest = {
        'campaign': name,
        'description': camp.get('description') or '',
        'generated': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'destination': str(dest),
        'policy': ('verified tools only' if require else
                   'INCLUDES UNVERIFIED TOOLS (--allow-unverified)'),
        'sent': [{'key': c.get('key'), 'name': c.get('name'),
                  'verified_on': _verified_machines(c),
                  'sha': c.get('pinned_sha') or c.get('head_sha')} for c in send],
        'held_back': held,
        'missing_keys': res['missing_keys'],
    }
    if not dry_run:
        (dest / 'campaign-manifest.json').write_text(
            json.dumps(manifest, indent=2) + '\n')
    return {'campaign': name, 'destination': str(dest), 'dry_run': dry_run,
            'sent': len(send), 'held_back': len(held),
            'missing_keys': res['missing_keys'],
            'policy': manifest['policy'],
            'written': [str(w) for w in written if w][:40],
            'lint_problems': lint,
            'held_back_detail': held}
