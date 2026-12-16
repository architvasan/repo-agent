"""Focus lists: the skills YOU want worked on, in the order you want them.

WHY THIS EXISTS
Without this, the question "what should be ported or validated next?" is answered
by whoever is at the keyboard -- which in practice meant an agent choosing its own
next target from a 400-card corpus and reporting back on work nobody asked for.
Several useful things got done in a jumble while things that mattered more waited.

A focus list inverts that. You name the skills; the agent works the list and
records progress against YOUR items. It cannot add items, and it cannot mark an
item done without saying what it did.

WHAT THIS IS NOT
It is not a verification record. An item's state says what WORK happened, never
whether a tool is proven -- that lives on the card, where a tier can only be
stamped by a run that really happened. An item marked 'validated' here means
someone did validation work and wrote down the evidence; read the card to learn
what the evidence actually showed. Keeping those apart is the difference between
a task tracker and a claim about a tool.
"""

from __future__ import annotations

import json
from pathlib import Path

DEFAULT_FILE = 'focus.json'

# What has HAPPENED to an item, not what is TRUE about the tool.
#   todo       -- you put it on the list; nobody has started
#   claimed    -- someone is working it right now (so two agents do not collide)
#   ported     -- an install/recipe exists where it did not before
#   validated  -- validation work was done AND evidence was recorded
#   blocked    -- work stopped for a stated reason
#   dropped    -- you took it off the list; kept, not deleted, so the record of
#                 having asked survives
ITEM_STATES = ('todo', 'claimed', 'ported', 'validated', 'blocked', 'dropped')

# States a human sets, versus states the worker sets. An agent must not be able to
# put something on your list or quietly take it off.
USER_ONLY = ('todo', 'dropped')


def now() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _path(cfg, name: str = DEFAULT_FILE) -> Path:
    base = (cfg or {}).get('state_dir') or (cfg or {}).get('corpus_dir') or '.'
    return Path(base) / name


def load(cfg) -> dict:
    p = _path(cfg)
    if not p.exists():
        return {'lists': {}}
    try:
        d = json.loads(p.read_text() or '{}')
    except json.JSONDecodeError:
        # Never let a corrupt file read as "you asked for nothing".
        return {'lists': {}, 'unreadable': str(p)}
    d.setdefault('lists', {})
    return d


def save(cfg, data: dict) -> Path:
    p = _path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=1, sort_keys=True) + '\n')
    return p


def create(cfg, name: str, note: str = '', machine: str = 'aurora',
           by: str = '') -> dict:
    if not (name or '').strip():
        raise ValueError('a focus list needs a name')
    data = load(cfg)
    if name in data['lists']:
        raise ValueError(f'focus list {name!r} already exists; add to it instead')
    data['lists'][name] = {
        'created': now(), 'created_by': by, 'note': note,
        'machine': machine or 'aurora', 'items': [],
    }
    save(cfg, data)
    return data['lists'][name]


def _list(data: dict, name: str) -> dict:
    if name not in data.get('lists', {}):
        known = sorted(data.get('lists', {}))
        raise KeyError(f'no focus list {name!r}'
                       + (f'; known: {", ".join(known)}' if known else ''))
    return data['lists'][name]


def add(cfg, name: str, keys: list[str], corpus_keys: set[str] | None = None,
        by: str = '') -> dict:
    """Put cards on the list, in the order given -- that order IS the priority.

    A key the corpus does not know is still accepted, and flagged. You may well
    want to port something that has no card yet; refusing it would make the list
    useless for exactly the case where it helps most.
    """
    data = load(cfg)
    lst = _list(data, name)
    have = {i['key'] for i in lst['items']}
    added, dupes, unknown = [], [], []
    for k in keys:
        k = (k or '').strip()
        if not k or k in have:
            if k:
                dupes.append(k)
            continue
        item = {'key': k, 'state': 'todo', 'added': now(), 'added_by': by,
                'history': [], 'evidence': '', 'note': ''}
        if corpus_keys is not None and k not in corpus_keys:
            item['not_in_corpus'] = (
                'No card with this key. Kept on the list anyway -- wanting a tool '
                'that has no card yet is a normal reason to put it here. Porting '
                'it means creating the card.')
            unknown.append(k)
        lst['items'].append(item)
        have.add(k)
        added.append(k)
    save(cfg, data)
    return {'list': name, 'added': added, 'already_present': dupes,
            'not_in_corpus': unknown, 'total': len(lst['items'])}


def set_state(cfg, name: str, key: str, state: str, *, by: str = '',
              evidence: str = '', note: str = '', actor_is_user: bool = False) -> dict:
    """Move one item, and require a reason for the states that assert work.

    'ported', 'validated' and 'blocked' all claim something happened. An item that
    reached them with no evidence is indistinguishable from one nobody touched, so
    evidence is required rather than encouraged.
    """
    if state not in ITEM_STATES:
        raise ValueError(f'state must be one of {ITEM_STATES}, got {state!r}')
    if state in USER_ONLY and not actor_is_user:
        raise PermissionError(
            f"only the person who owns the list may set {state!r}: an agent must "
            'not be able to add work to your list or quietly take it off')
    if state in ('ported', 'validated', 'blocked') and not (evidence or '').strip():
        raise ValueError(
            f'"{state}" asserts that something happened, so it needs evidence: '
            'pass --evidence with a job id, a log path, a card key, or the '
            'measured failure')
    data = load(cfg)
    lst = _list(data, name)
    for item in lst['items']:
        if item['key'] != key:
            continue
        item['history'].append({'at': now(), 'from': item['state'], 'to': state,
                                'by': by, 'evidence': evidence, 'note': note})
        item['state'] = state
        if evidence:
            item['evidence'] = evidence
        if note:
            item['note'] = note
        save(cfg, data)
        return item
    raise KeyError(f'{key!r} is not on focus list {name!r}')


def next_up(cfg, name: str, limit: int = 5) -> dict:
    """What to work on now: the first untouched items, in your order."""
    data = load(cfg)
    lst = _list(data, name)
    todo = [i for i in lst['items'] if i['state'] == 'todo']
    claimed = [i for i in lst['items'] if i['state'] == 'claimed']
    return {
        'list': name, 'machine': lst.get('machine'), 'note': lst.get('note'),
        'next': [{'key': i['key'], 'not_in_corpus': i.get('not_in_corpus', '')}
                 for i in todo[:max(0, limit)]],
        'already_claimed': [i['key'] for i in claimed],
        'remaining_todo': len(todo),
        'order_is_priority': 'Items are worked in the order you added them.',
    }


def summary(cfg, name: str | None = None) -> dict:
    data = load(cfg)
    out = {}
    for n, lst in data.get('lists', {}).items():
        if name and n != name:
            continue
        counts = {s: 0 for s in ITEM_STATES}
        for i in lst['items']:
            counts[i['state']] = counts.get(i['state'], 0) + 1
        out[n] = {
            'note': lst.get('note'), 'machine': lst.get('machine'),
            'created': lst.get('created'), 'total': len(lst['items']),
            'counts': counts,
            'items': [{'key': i['key'], 'state': i['state'],
                       'evidence': i.get('evidence', ''),
                       'not_in_corpus': i.get('not_in_corpus', ''),
                       'moves': len(i.get('history', []))}
                      for i in lst['items']],
        }
    return {'lists': out, 'unreadable': data.get('unreadable'),
            'what_a_state_means': (
                "An item's state describes WORK, not proof. 'validated' means "
                'validation work was done and evidence written down; read the '
                'card to see what that evidence showed.')}
