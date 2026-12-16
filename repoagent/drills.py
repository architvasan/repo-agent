"""Tag-team skill drills: a weaker agent tries to USE a skill, Claude fixes the
skill, and the next attempt starts from a clean context.

WHY THIS EXISTS
A card can be true in every field and still be unusable. Measured on 2026-12-16:
a reader who followed a verified card -- its own module load, then its own stated
import -- succeeded 1 time in 29. The cards named WHAT to import and never WHICH
interpreter could, and 159 environments existed across two roots. Nothing in the
corpus was false; the cards were simply not followable.

Only an agent actually trying to use a skill finds that class of defect, because
it is a defect of OMISSION. Reviewing a card cannot reveal what the card fails to
say. So the loop is: give one skill to a fresh agent, watch where it stumbles,
fix the card, and run a FRESH agent again.

CLEAN CONTEXT IS STRUCTURAL, NOT A PROMISE
Each attempt is its own record with its own transcript. Nothing carries over
between attempts except the rewritten card, because that is the only thing whose
change we are trying to measure. An attempt that reused context would conflate
"the card got better" with "the agent remembered".

WHAT A PASS MEANS, AND WHAT IT DOES NOT
An attempt is recorded as the agent's own claim plus its evidence. This module
deliberately does NOT decide that a drill succeeded: an agent asserting success
is not success, and that is the whole failure mode this corpus exists to prevent.
A human (or Claude) reads the transcript and records a verdict explicitly.
"""

from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

DEFAULT_FILE = 'drills.json'

# An attempt's own account of itself. 'claimed_pass' is what the AGENT said;
# 'verdict' is what a reader concluded. Two fields, never one -- the same
# discipline the cards use for claimed_sha vs observed_sha, and for the same
# reason: collapsing them loses the ability to notice they disagree.
ATTEMPT_STATES = ('running', 'claimed_pass', 'claimed_fail', 'no_verdict', 'aborted')
VERDICTS = ('unreviewed', 'genuine_pass', 'false_pass', 'genuine_fail', 'harness_fault')


def now() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _path(cfg, name: str = DEFAULT_FILE) -> Path:
    base = (cfg or {}).get('state_dir') or (cfg or {}).get('corpus_dir') or '.'
    return Path(base) / name


def load(cfg) -> dict:
    p = _path(cfg)
    if not p.exists():
        return {'drills': []}
    try:
        d = json.loads(p.read_text() or '{}')
    except json.JSONDecodeError:
        # A corrupt file must not look like "no drills ever ran".
        return {'drills': [], 'unreadable': str(p)}
    d.setdefault('drills', [])
    return d


def save(cfg, data: dict) -> Path:
    p = _path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=1, sort_keys=True) + '\n')
    return p


def resolve_model(name: str, known: list[str] | None = None) -> dict:
    """Match a loosely-typed model name to one the app knows.

    People type 'inkling 2 small', 'inkling-2-small' or 'Inkling2Small' for the
    same thing. Guessing silently would be worse than asking, so this always
    reports WHAT it matched and HOW confident it is, and never rewrites the
    caller's string without saying so.
    """
    raw = (name or '').strip()
    known = list(known or [])
    if not raw:
        return {'given': raw, 'resolved': '', 'how': 'nothing given', 'confident': False}

    def norm(s: str) -> str:
        return re.sub(r'[^a-z0-9]', '', s.lower())

    n = norm(raw)
    exact = [k for k in known if norm(k) == n]
    if exact:
        return {'given': raw, 'resolved': exact[0], 'how': 'exact match ignoring '
                'punctuation and case', 'confident': True}
    # Substring either way: 'inkling' should find 'inkling-2-small'.
    subs = [k for k in known if n and (n in norm(k) or norm(k) in n)]
    if len(subs) == 1:
        return {'given': raw, 'resolved': subs[0],
                'how': 'the only known model whose name contains, or is contained '
                       'by, what you typed', 'confident': True}
    if len(subs) > 1:
        return {'given': raw, 'resolved': '', 'candidates': sorted(subs),
                'how': f'{len(subs)} models match that fragment; pick one',
                'confident': False}
    close = difflib.get_close_matches(n, [norm(k) for k in known], n=3, cutoff=0.6)
    if close:
        back = [k for k in known if norm(k) in close]
        if len(back) == 1:
            return {'given': raw, 'resolved': back[0], 'how': 'closest spelling',
                    'confident': False,
                    'check_this': 'Matched by similarity, not exactly. Confirm it '
                                  'is the model you meant before trusting a result.'}
        return {'given': raw, 'resolved': '', 'candidates': sorted(back),
                'how': 'several similar spellings', 'confident': False}
    return {'given': raw, 'resolved': '', 'candidates': sorted(known),
            'how': 'no match; the name is passed through unchanged',
            'confident': False,
            'check_this': 'Nothing known by that name. It will be used verbatim, '
                          'so a typo here becomes a request for a model that does '
                          'not exist.'}


def start(cfg, skill_key: str, model: str, machine: str = 'aurora',
          requester: str = '', known_models: list[str] | None = None) -> dict:
    """Open a drill for one skill against one model."""
    if not skill_key:
        raise ValueError('a drill needs a skill to drill')
    data = load(cfg)
    m = resolve_model(model, known_models)
    d = {
        'id': f"drill-{len(data['drills']) + 1:04d}",
        'skill_key': skill_key,
        'model': m.get('resolved') or (model or '').strip(),
        'model_input': model,
        'model_match': m,
        'machine': machine or 'aurora',
        'requester': requester,
        'opened': now(),
        'closed': '',
        'attempts': [],
        'card_fixes': [],
    }
    data['drills'].append(d)
    save(cfg, data)
    return d


def _find(data: dict, drill_id: str) -> dict:
    for d in data.get('drills', []):
        if d.get('id') == drill_id:
            return d
    raise KeyError(f'no drill {drill_id}')


def record_attempt(cfg, drill_id: str, *, steps: int, state: str,
                   transcript: str = '', evidence: str = '',
                   problems: str = '', card_sha: str = '') -> dict:
    """Record one fresh-context attempt.

    card_sha ties the attempt to the exact card text the agent read. Without it,
    a later reader cannot tell whether attempt 3 beat attempt 1 because the card
    improved or because the agent got lucky.
    """
    if state not in ATTEMPT_STATES:
        raise ValueError(f'state must be one of {ATTEMPT_STATES}, got {state!r}')
    data = load(cfg)
    d = _find(data, drill_id)
    a = {
        'n': len(d['attempts']) + 1,
        'at': now(),
        'steps': steps,
        'state': state,
        'card_sha': card_sha,
        'transcript': transcript,
        'evidence': evidence,
        'problems_reported_by_agent': problems,
        'verdict': 'unreviewed',
        'verdict_note': '',
        'context': 'fresh - this attempt shares nothing with earlier ones but the card',
    }
    d['attempts'].append(a)
    save(cfg, data)
    return a


def review_attempt(cfg, drill_id: str, n: int, verdict: str, note: str = '') -> dict:
    """Record what a READER concluded, separately from what the agent claimed.

    A 'claimed_pass' reviewed as 'false_pass' is the single most valuable record
    this module can hold: it is an agent asserting success without it.
    """
    if verdict not in VERDICTS:
        raise ValueError(f'verdict must be one of {VERDICTS}, got {verdict!r}')
    data = load(cfg)
    d = _find(data, drill_id)
    for a in d['attempts']:
        if a.get('n') == n:
            a['verdict'] = verdict
            a['verdict_note'] = note
            a['reviewed_at'] = now()
            save(cfg, data)
            return a
    raise KeyError(f'drill {drill_id} has no attempt {n}')


def record_fix(cfg, drill_id: str, what: str, why: str, by: str = 'claude',
               after_attempt: int = 0) -> dict:
    """Record a card rewrite made in response to an attempt."""
    data = load(cfg)
    d = _find(data, drill_id)
    f = {'at': now(), 'what': what, 'why': why, 'by': by,
         'after_attempt': after_attempt}
    d['card_fixes'].append(f)
    save(cfg, data)
    return f


def close(cfg, drill_id: str, outcome: str = '') -> dict:
    data = load(cfg)
    d = _find(data, drill_id)
    d['closed'] = now()
    d['outcome'] = outcome
    save(cfg, data)
    return d


def progress(d: dict) -> dict:
    """Did rewriting the card actually help?

    Reports steps-to-outcome per attempt. Fewer steps on a later attempt is the
    signal that a fix landed; the same count with a different failure is a
    DIFFERENT defect, not progress, and this keeps them distinguishable.
    """
    rows = [{'n': a['n'], 'steps': a.get('steps'), 'state': a.get('state'),
             'verdict': a.get('verdict'), 'card_sha': (a.get('card_sha') or '')[:12]}
            for a in d.get('attempts', [])]
    genuine = [r for r in rows if r['verdict'] == 'genuine_pass']
    first, last = (rows[0] if rows else None), (rows[-1] if rows else None)
    delta = None
    if first and last and first is not last:
        fs, ls = first.get('steps'), last.get('steps')
        if isinstance(fs, int) and isinstance(ls, int):
            delta = fs - ls
    return {
        'attempts': rows,
        'fixes': len(d.get('card_fixes', [])),
        'reached_genuine_pass': bool(genuine),
        'first_genuine_pass_attempt': genuine[0]['n'] if genuine else None,
        'steps_saved_first_to_last': delta,
        'caution': ('A drop in steps is evidence the card improved only if the '
                    'attempts ran against DIFFERENT card_shas. Same sha, fewer '
                    'steps, is run-to-run variance.'),
    }
