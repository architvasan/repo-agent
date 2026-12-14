"""Corpus-first -> live fallback -> auto-ingest, with preference as a hard pin.

Every miss the live fallback answers becomes a card, so the same question is free
next time. That accretion is the whole reason discovery is corpus-backed rather
than a bare `gh search` each time.

Preference resolves the widen/narrow tension (DESIGN.md -> Tension 2): a per-task
pin BINDS, and when the pinned card cannot serve, the escape hatch is reported
rather than silently substituted.
"""
from __future__ import annotations

from . import cards, index, store, usagelog
from .sources import github as gh_source

MIN_SCORE = 2.0


def _pref_match(card: dict, task: str) -> str | None:
    t = (task or '').lower()
    for pattern in (card.get('preference') or {}):
        p = pattern.lower().strip()
        if not p:
            continue
        if p == '*' or p in t or all(w in t for w in p.split()):
            return pattern
    return None


def _unusable_reason(card: dict) -> str | None:
    if card.get('unresolved'):
        return f"card is unresolved: {card['unresolved']}"
    if card.get('archived'):
        return 'upstream repository is archived'
    if not card.get('origin'):
        return 'card has no resolvable origin'
    return None


def find(cfg, task: str, limit: int = 5, agent: str = 'unknown',
         allow_live: bool = True, min_score: float = MIN_SCORE,
         log: bool = True) -> dict:
    corpus = store.read_cards(cfg)
    by_key = {c['key']: c for c in corpus if c.get('key')}

    # 1. Preference pins bind before any ranking happens.
    pinned = []
    for c in corpus:
        pat = _pref_match(c, task)
        if pat:
            pinned.append((pat, c))

    results: list[dict] = []
    escape: dict | None = None
    for pat, c in pinned:
        reason = _unusable_reason(c)
        if reason:
            escape = {
                'pinned_card': c['key'],
                'pattern': pat,
                'reason': reason,
                'must_report': (
                    f"You were told to use `{c.get('origin') or c.get('name')}` for this "
                    f"task (preference '{pat}'), but it cannot serve: {reason}. "
                    f"Say so explicitly before using anything else."),
            }
            continue
        results.append({'card': c, 'score': 999.0, 'how': 'preference',
                        'pinned_by': pat})

    # 2. Corpus-first ranking.
    ranked = index.vector_search(cfg, task, limit=limit * 3)
    if ranked is not None:
        corpus_hits = [{'card': by_key[r['key']], 'score': r['score'], 'how': 'vector'}
                       for r in ranked if r['key'] in by_key]
    else:
        corpus_hits = index.keyword_search(corpus, task, limit=limit * 3)

    have = {r['card']['key'] for r in results}
    # A card whose own escape hatch fired must not reappear as a plain hit - the
    # agent was just told it cannot serve.
    if escape:
        have.add(escape['pinned_card'])
    for r in corpus_hits:
        if r['card']['key'] not in have:
            results.append(r)
            have.add(r['card']['key'])

    best = max((r['score'] for r in results), default=0.0)
    live_ingested = 0

    # 3. Live fallback on a weak corpus answer - then ingest so it is never
    #    weak for this question again.
    if allow_live and best < min_score and not pinned:
        new = gh_source.fetch(cfg, terms=task, limit=3)
        enriched = []
        for c in new:
            if c['key'] in by_key:
                continue
            enriched.append(gh_source.pin_card(cfg, c))
        if enriched:
            store.upsert(cfg, enriched, source='github')
            live_ingested = len(enriched)
            for c in enriched:
                results.append({'card': c, 'score': min_score, 'how': 'live-ingest'})

    results.sort(key=lambda r: -r['score'])
    results = results[:limit]

    top = results[0]['card'] if results else None
    if log:
        usagelog.record(cfg, task=task, card=top, agent=agent,
                        how=(results[0]['how'] if results else 'miss'),
                        served=bool(top),
                        note=(escape or {}).get('reason', ''))

    return {
        'task': task,
        'results': [{
            'key': r['card']['key'],
            'origin': r['card'].get('origin'),
            'name': r['card'].get('name'),
            'score': r['score'],
            'how': r['how'],
            'pinned_by': r.get('pinned_by'),
            'capability': r['card'].get('capability'),
            # The shelf a human would find it on. Reported, never matched against:
            # retrieval stays free-text so a task phrasing is not forced into a
            # controlled vocabulary.
            'subject': r['card'].get('subject'),
            'warnings': cards.serve_warnings(r['card'], cfg.get('drift_ttl_days', 7)),
        } for r in results],
        'escape_hatch': escape,
        'live_ingested': live_ingested,
        'searched_with': ('vector' if ranked is not None else 'keyword'),
        'corpus_size': len(corpus),
    }


def serve(cfg, key: str, agent: str = 'unknown', task: str = '') -> dict:
    """Hand one card to an agent as the emitted skill text, and log the serve."""
    from . import emit
    card = store.get(cfg, key)
    if not card:
        usagelog.record(cfg, task=task or key, card=None, agent=agent,
                        how='serve', served=False, note='no such card')
        return {'ok': False, 'error': f'no card {key!r}'}
    usagelog.record(cfg, task=task or key, card=card, agent=agent, how='serve')
    return {
        'ok': True,
        'key': key,
        'skill': emit.render(card, cfg),
        'subject': card.get('subject'),
        'warnings': cards.serve_warnings(card, cfg.get('drift_ttl_days', 7)),
        'sha_served': card.get('pinned_sha') or card.get('head_sha'),
    }
