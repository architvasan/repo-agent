"""Nightly drift sweep - deterministic, therefore safe to run unattended.

Compares upstream HEAD to the commit each card's claims were verified against.
Divergence marks the card `drifted`; it never silently refreshes the pin, because
a pin is the record of what was checked, not of what is current.
"""
from __future__ import annotations

from datetime import date, timedelta

from . import cards, gh, store


def _stale(datestr: str | None, ttl_days: int) -> bool:
    if not datestr:
        return True
    try:
        d = date.fromisoformat(datestr)
    except ValueError:
        return True
    return (date.today() - d) > timedelta(days=ttl_days)


def sweep(cfg, limit: int | None = None, only_stale: bool = True,
          only_pinned: bool = False) -> dict:
    ttl = cfg.get('drift_ttl_days', 7)
    corpus = [c for c in store.read_cards(cfg)
              if (c.get('origin') or '').startswith('github.com/')]
    if only_pinned:
        corpus = [c for c in corpus if c.get('pinned_sha')]
    if only_stale:
        corpus = [c for c in corpus if _stale(c.get('head_checked'), ttl)]
    if limit:
        corpus = corpus[:limit]

    updates, newly_drifted, errors = [], [], []
    for c in corpus:
        repo = c['origin'].split('github.com/', 1)[1]
        try:
            head = gh.head_sha(cfg, repo, c.get('tracks'))
        except gh.GhError as e:
            errors.append({'key': c['key'], 'error': str(e)[:160]})
            continue
        upd = {'kind': c['kind'], 'origin': c['origin'], 'key': c['key'],
               'head_sha': head, 'head_checked': cards.today()}
        if c.get('pinned_sha') and head != c['pinned_sha'] and not c.get('drifted'):
            upd['drifted'] = True
            newly_drifted.append(c['key'])
        elif c.get('pinned_sha') and head == c['pinned_sha'] and c.get('drifted'):
            upd['drifted'] = False
        updates.append(upd)

    if updates:
        store.upsert(cfg, updates, source=None)
    with store.corpus_lock(cfg):
        st = store.load_state(cfg)
        st.setdefault('drift', {})['last_sweep'] = cards.now()
        st['drift']['last_checked'] = len(updates)
        store.save_state(cfg, st)

    return {'checked': len(updates), 'newly_drifted': newly_drifted,
            'errors': errors, 'skipped_fresh': None if not only_stale else True}


def board(cfg) -> dict:
    """View #2 of the human surface."""
    ttl = cfg.get('drift_ttl_days', 7)
    corpus = store.read_cards(cfg)
    return {
        'drifted': [{'key': c['key'], 'pinned': c.get('pinned_sha'),
                     'head': c.get('head_sha'), 'verified': c.get('pinned_verified')}
                    for c in corpus if c.get('drifted')],
        'never_verified': [c['key'] for c in corpus
                           if not c.get('pinned_sha') and not c.get('unresolved')],
        'stale_check': [c['key'] for c in corpus
                        if _stale(c.get('head_checked'), ttl)],
        'archived': [c['key'] for c in corpus if c.get('archived')],
        'unresolved': [{'key': c['key'], 'note': c['unresolved']}
                       for c in corpus if c.get('unresolved')],
        'platforms_unverified': [
            {'key': c['key'], 'platform': p}
            for c in corpus for p, e in (c.get('platforms') or {}).items()
            if not e.get('verified_on')],
        'platforms_partially_verified': [
            {'key': c['key'], 'platform': p, 'tier': e['verified_on'].get('tier')}
            for c in corpus for p, e in (c.get('platforms') or {}).items()
            if isinstance(e.get('verified_on'), dict)
            and int(e['verified_on'].get('tier') or 0) < 3],
        'verification_sweeps': store.load_state(cfg).get('verification', {}),
    }
