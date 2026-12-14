"""Live GitHub discovery - the fallback that makes a corpus MISS productive.

Corpus-first, then live search on miss, then auto-ingest the winner (DESIGN.md ->
Q2 round 2). This is the only source that reaches the public universe, and it is
deliberately the last one tried: every miss it answers becomes a card, so the
same question is free next time. That is what keeps `gh search` off the rate
limit phone-a-repo's own docs name as the binding constraint.
"""
from __future__ import annotations

from .. import cards, gh
from . import register


@register('github')
def fetch(cfg, terms: str = '', limit: int = 5, **_) -> list[dict]:
    """Live `gh search repos` candidates, as cards."""
    terms = (terms or '').strip()
    if not terms or not gh.available(cfg):
        return []
    try:
        rows = gh.search_repos(cfg, terms, limit=limit)
    except gh.GhError:
        return []
    out = []
    for r in rows:
        if not r.get('full_name'):
            continue
        c = cards.new_card('git', f"github.com/{r['full_name']}", source='github')
        c['capability'] = r.get('description') or ''
        c['archived'] = bool(r.get('archived'))
        c['task_phrasings'] = [terms]
        c['provenance'] = {'gh_search_terms': terms, 'stars': r.get('stars'),
                           'updated_at': r.get('updated_at')}
        out.append(c)
    return out


def pin_card(cfg, card: dict) -> dict:
    """Attach upstream truth: canonical name, HEAD, archived, rename.

    Writes head_sha/head_checked but NOT pinned_sha - a pin means "claims were
    verified against this commit", and nothing has been verified yet. Conflating
    the two is exactly the collapse DESIGN.md's two-field rule exists to stop.
    """
    origin = card.get('origin') or ''
    if not origin.startswith('github.com/'):
        return card
    repo = origin.split('github.com/', 1)[1]
    try:
        meta = gh.pin(cfg, repo)
    except gh.GhError as e:
        card['pin_error'] = str(e)
        return card
    canon = cards.norm_origin(f"github.com/{meta['full_name']}")
    if canon != origin:
        card['renamed_from'] = origin
        card['origin'] = canon
        card['url'] = f'https://{canon}'
        card['key'] = cards.norm_key(card)
    card['head_sha'] = meta['head_sha']
    card['head_checked'] = cards.today()
    card['tracks'] = card.get('tracks') or meta['default_branch']
    card['archived'] = meta['archived']
    card['stars'] = meta.get('stars')
    card['license'] = meta.get('license')
    if not card.get('capability') and meta.get('description'):
        card['capability'] = meta['description']
    if card.get('pinned_sha') and card['pinned_sha'] != meta['head_sha']:
        card['drifted'] = True
    return card
