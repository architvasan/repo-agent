"""Requests for tools the corpus does not have, and the record of installing them.

route() names a gap: a capability the prompt asked for that no card provides.
Naming it is where the system stopped, so the same gap was rediscovered by hand
every time -- the GLP1R question needed an efficacy predictor and a membrane
builder, both absent, and nothing recorded that anyone had looked.

A request here is a FIRST-CLASS RECORD, not a note. It carries who asked, what
capability is missing, and what the prompt was, because a gap without a
requester is a wish and cannot be prioritised.

THE DISCIPLINE THAT MATTERS: a request and an installation are separate facts,
in separate fields, exactly as `install`/`install_literal` and
`claimed_sha`/`observed_sha` are separate. `requested` says someone wants it.
`candidate` says someone proposed a specific repository. `installed` says a
real install ran and what it produced. Collapsing them is how "we should get a
membrane builder" becomes "we have a membrane builder" with nobody lying at any
single step.

A candidate is NEVER promoted to a card by this module. Turning a fetched
README into an executable recipe is the step that needs a human, and it stays
that way: `promote_blocked_because` says so on every candidate.
"""
from __future__ import annotations

import datetime
import re

STATES = ('requested', 'candidate', 'installing', 'installed', 'rejected')

# Capability names route() can report as gaps. A request for something outside
# this vocabulary is still accepted -- the point is to hear about gaps, not to
# police them -- but it is flagged so the vocabulary can grow deliberately.
#
# Imported SOFTLY on purpose. These two modules are related (route names a gap,
# this records what to do about it) but neither needs the other to work, and
# making one import the other hard would force them to merge in a fixed order.
# Stacking PRs like that already cost an afternoon in this repo: PRs targeting
# each other's branches reported "MERGED" while main had none of the changes.
# Without route, every capability is simply unflagged rather than wrongly
# flagged unknown.
try:                                                              # pragma: no cover
    from .route import CAPABILITY_TERMS
except ImportError:                                               # pragma: no cover
    CAPABILITY_TERMS = {}


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def request(capability: str, requester: str, prompt: str = '', why: str = '',
            machine: str = 'aurora') -> dict:
    """Record that a capability is missing and someone wants it."""
    if not (capability or '').strip():
        raise ValueError('a gap request needs a capability')
    if not (requester or '').strip():
        # Same rule as a user review: an unattributed request is a rumour, and
        # nobody can be asked what they actually needed.
        raise ValueError('a gap request needs a requester: '
                         'an unattributed request cannot be prioritised')
    cap = capability.strip().lower()
    return {
        'capability': cap,
        # None (not False) when there is no vocabulary to check against:
        # 'nobody checked' and 'checked, unknown' are different facts.
        'known_vocabulary': (cap in CAPABILITY_TERMS) if CAPABILITY_TERMS else None,
        'requester': requester.strip(),
        'prompt': (prompt or '').strip()[:2000],
        'why': (why or '').strip()[:2000],
        'machine': machine,
        'state': 'requested',
        'requested_at': now(),
        # Separate fields for separate facts. None means NOT YET, never "no".
        'candidate': None,
        'installed': None,
        'rejected_why': '',
        'history': [{'at': now(), 'state': 'requested', 'by': requester.strip()}],
    }


def propose(req: dict, origin: str, by: str, rationale: str = '') -> dict:
    """Name a specific repository that might fill the gap. NOT an install."""
    if not (origin or '').strip():
        raise ValueError('a candidate needs an origin')
    if not (by or '').strip():
        raise ValueError('a candidate needs a proposer')
    o = origin.strip()
    if not re.match(r'^[\w.-]+/[\w.-]+/[\w.-]+$|^[\w.-]+/[\w.-]+$', o.replace('https://', '')):
        raise ValueError(f'origin does not look like a repository path: {o!r}')
    out = dict(req)
    out['candidate'] = {
        'origin': o, 'proposed_by': by.strip(), 'rationale': (rationale or '').strip()[:2000],
        'proposed_at': now(),
        # Stated on every candidate, so it cannot be mistaken for a green light.
        'promote_blocked_because':
            'A candidate is a POINTER, not a recipe. Turning a fetched README into '
            'agent-executable install steps is the step that requires a human to '
            'read it: nothing here may generate and run install commands from '
            'fetched text unattended. Promote it with the normal card flow, where '
            'install and install_literal stay distinct and a verification can only '
            'be stamped by a run that really happened.',
    }
    out['state'] = 'candidate'
    out['history'] = list(req.get('history') or []) + [
        {'at': now(), 'state': 'candidate', 'by': by.strip(), 'origin': o}]
    return out


def record_install(req: dict, by: str, machine: str, key: str = '',
                   import_module: str = '', evidence: str = '',
                   succeeded: bool = True, detail: str = '') -> dict:
    """Record that an install was ACTUALLY RUN, and what came of it."""
    if not (req.get('candidate') or {}).get('origin'):
        raise ValueError('cannot record an install for a request with no candidate: '
                         'propose() a repository first, so what was installed is known')
    if not (by or '').strip():
        raise ValueError('an install record needs who ran it')
    if not (evidence or '').strip():
        # The rule the whole corpus runs on: a claim with no evidence pointer is
        # not a claim anyone can check later.
        raise ValueError('an install record needs evidence: a log path, a job id, '
                         'or a command whose output can be re-read')
    out = dict(req)
    out['installed'] = {
        'by': by.strip(), 'machine': machine, 'at': now(),
        'succeeded': bool(succeeded),
        'card_key': key or '',
        'import_module': import_module or '',
        'evidence': evidence.strip(),
        'detail': (detail or '').strip()[:4000],
        # Installing is not verifying. A pip install that exits 0 says the files
        # arrived, not that the tool runs on this machine's hardware.
        'note': 'An install is not a verification. This records that the install ran; '
                'whether the tool WORKS here is a separate claim, stamped only by a '
                'run on the machine.',
    }
    out['state'] = 'installed' if succeeded else 'candidate'
    out['history'] = list(req.get('history') or []) + [
        {'at': now(), 'state': out['state'], 'by': by.strip(),
         'succeeded': bool(succeeded)}]
    return out


def reject(req: dict, by: str, why: str) -> dict:
    if not (why or '').strip():
        raise ValueError('a rejection needs a reason: "no" without a reason gets re-asked')
    out = dict(req)
    out['state'] = 'rejected'
    out['rejected_why'] = why.strip()
    out['history'] = list(req.get('history') or []) + [
        {'at': now(), 'state': 'rejected', 'by': (by or '').strip(), 'why': why.strip()}]
    return out


def summarize(requests: list[dict]) -> dict:
    """Counts by state, and the open gaps in request order."""
    by_state: dict[str, int] = {}
    for r in requests:
        by_state[r.get('state', '?')] = by_state.get(r.get('state', '?'), 0) + 1
    open_caps = [r['capability'] for r in requests
                 if r.get('state') in ('requested', 'candidate', 'installing')]
    return {'total': len(requests), 'by_state': by_state,
            'open_capabilities': open_caps,
            'unknown_vocabulary': sorted({r['capability'] for r in requests
                                          if r.get('known_vocabulary') is False})}


# ---- persistence -----------------------------------------------------------
# Requests live beside the corpus, in their own file. They are NOT cards: a card
# describes a tool that exists, and the whole point of a request is that one
# does not. Keeping them in metadata.jsonl would put wishes and verified tools
# in the same stream, which is how a wish gets read as a tool.

def requests_path(cfg):
    return cfg.corpus_dir / '_gaps' / 'requests.jsonl'


def read_requests(cfg) -> list[dict]:
    import json as _json
    p = requests_path(cfg)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(errors='replace').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(_json.loads(line))
        except _json.JSONDecodeError:
            # A corrupt line is skipped, not fatal: one bad write must not make
            # every other recorded gap unreadable.
            continue
    return out


def write_requests(cfg, requests: list[dict]) -> None:
    import json as _json
    from . import store as _store
    p = requests_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    _store._atomic_write(p, '\n'.join(_json.dumps(r, sort_keys=True) for r in requests) + '\n')


def upsert(cfg, req: dict) -> list[dict]:
    """Replace the request for this (capability, requester), or append it.

    Keyed on both: two people wanting the same capability is two data points,
    not one, and collapsing them loses who to go back to.
    """
    rows = read_requests(cfg)
    k = (req.get('capability'), req.get('requester'))
    found = False
    for i, r in enumerate(rows):
        if (r.get('capability'), r.get('requester')) == k:
            rows[i] = req
            found = True
            break
    if not found:
        rows.append(req)
    write_requests(cfg, rows)
    return rows
