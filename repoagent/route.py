"""Pick the right skills for a free-text prompt, and account for every card.

WHY THIS IS SHAPED THE WAY IT IS

Every invariant below exists because the obvious version of this function
already failed in practice, in this repository, on this corpus:

  CONSERVATION.  A hand-rolled selector built a "ready" pack by copying
  `src / card_name` and appending to a list when the directory existed. When it
  did not exist the card vanished: not selected, not reported, not counted. It
  dropped 17 of 38 eligible tools -- chai-lab, RFdiffusionIDP, BindCraft2,
  Genie3, foundry, Proteina -- and the summary said "21 ready" with no hint that
  anything was missing. The tools were fine; the selector was broken, and
  because the count looked plausible the bug was invisible until someone asked
  "wasn't chai-lab tested?". So: every considered card leaves this function in
  exactly one of `selected` or `rejected`, each rejection carries a reason, and
  the caller can assert the totals reconcile.

  SUPERSEDE RESOLUTION.  The corpus holds several cards per tool. The card
  named `chai-lab` says "NOT THE VERSION IN USE: on aurora install
  msinclair-py-chai-lab instead. This card is kept for provenance." A selector
  that matches on capability alone hands back the provenance card and the agent
  installs the wrong fork. A match on a superseded card is therefore redirected
  to the definitive one, and the substitution is recorded rather than hidden.

  WORD BOUNDARIES ONLY.  A capability scan for GPCR vocabulary once reported
  hits for `camp` and `popc`. They were "campaign" and "popcornn". Substring
  matching invents evidence, so matching here is word-boundary only.

  NAMED GAPS.  Asked for a GLP1R agonist pipeline, the honest answer included
  "nothing here predicts efficacy". A router that always returns its top N
  cannot say that, and returning the nearest match for a capability nobody has
  is worse than returning nothing. Terms the prompt asks for that no card
  provides come back in `gaps`.

  NO FABRICATED CHAINING.  `consumes` and `produces` are empty on all 408 cards.
  Ordering the result as a pipeline would be invention, so this returns a
  ranked SET and states that the chaining fields are unpopulated.
"""
from __future__ import annotations

import re
from typing import Any

# Words that carry no selective signal. Matching on these makes everything look
# relevant, which is the same failure as matching on nothing.
STOP = frozenset('''
a an the and or of for to in on with without using use used via from by at as is are
be can could should would want need needs any all some that this these those it its
i we you they how what which when where why do does run make get give take find
tool tools skill skills please help me my our your thing stuff something anything
protein proteins design designing
'''.split())

# Terms that name a capability a card may or may not have. Kept explicit rather
# than mined from text: a vocabulary you can read is a vocabulary you can audit,
# and this is what lets `gaps` be meaningful instead of empty-by-construction.
CAPABILITY_TERMS = {
    'fold': ('fold', 'folding', 'structure prediction', 'cofold', 'co-fold'),
    'dock': ('dock', 'docking'),
    'pocket': ('pocket', 'cavity', 'binding site', 'site'),
    'backbone': ('backbone', 'diffusion', 'de novo', 'generate backbone'),
    'sequence': ('inverse folding', 'sequence design', 'mpnn'),
    'md': ('molecular dynamics', 'md', 'simulation', 'trajectory'),
    'freeenergy': ('free energy', 'binding affinity', 'mmgbsa', 'mm-gbsa', 'abfe', 'rbfe'),
    'kinetics': ('kinetics', 'residence time', 'koff', 'k_off', 'unbinding', 'msm'),
    'interface': ('interface', 'contact', 'epitope', 'iptm', 'ipsae'),
    'membrane': ('membrane', 'bilayer', 'lipid', 'popc', 'palmitoyl'),
    'efficacy': ('agonist', 'antagonist', 'efficacy', 'camp', 'arrestin',
                 'signalling', 'signaling', 'potency'),
    'developability': ('developability', 'solubility', 'aggregation', 'immunogenicity'),
    'weights': ('weights', 'checkpoint'),
}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_+-]{2,}", (text or '').lower()) if w not in STOP}


# Suffixes a term may pick up and still be the same term. Deliberately short:
# strict boundaries alone rejected `cofolding` for the prompt word `cofold`,
# which is a real match, while anything looser lets `camp` back into
# `campaign`. These five let fold/folding and dock/docking through, and none of
# them turns `camp` into `campaign` or `popc` into `popcornn`.
_SUFFIX = r'(?:s|es|ed|ing|er)?'


def _has_term(text: str, term: str) -> bool:
    """Word-boundary containment with light suffix tolerance.

    `camp` must not match `campaign`; `cofold` must match `cofolding`.
    """
    pat = rf'(?<![a-z0-9]){re.escape(term)}{_SUFFIX}(?![a-z0-9])'
    return re.search(pat, (text or '').lower()) is not None


def _overlap(prompt_words: set[str], text: str) -> set[str]:
    """Prompt words present in `text`, under the same suffix-tolerant rule."""
    return {w for w in prompt_words if _has_term(text, w) or
            any(_has_term(text, w[:-n]) for n in (1, 2, 3) if len(w) - n >= 4)}


def _card_text(card: dict) -> str:
    """Everything the card says, for loose word overlap."""
    parts = [card.get('name') or '', card.get('capability') or '', card.get('subject') or '']
    parts += list(card.get('task_phrasings') or [])
    parts += list(card.get('entry_points') or [])
    return ' '.join(parts)


def _declared_text(card: dict) -> str:
    """Only the fields where the curator states WHAT THE TOOL DOES.

    The distinction is not pedantry, it is the difference between a right and a
    wrong answer. Asked to cofold a complex, a prose scan ranked `westpa` first,
    because its description contains:

        "instead of a single static co-fold score"   -- an ALTERNATIVE to cofolding
        "trains on interface contact maps"           -- CONSUMES interface data
        "which predict efficacy better than affinity" -- a COMPARISON about efficacy

    westpa does none of those three things. A bag of words cannot tell "does X"
    from "is an alternative to X", "consumes X", or "beats X at predicting X",
    and the damage is not merely a bad rank: that false `efficacy` hit
    SUPPRESSED a gap which a separate hand audit had established as real -- the
    corpus has no efficacy predictor at all. A router that invents a provider
    stops reporting the gap, which is the one thing it most needed to say.

    So capability claims are read only from `capability` (the curator's one-line
    statement of purpose) and `capabilities_verified` (claims backed by a run).
    Matches anywhere else are kept, but marked unconfirmed and never allowed to
    close a gap.
    """
    parts = [card.get('capability') or '']
    # capabilities_verified entries are records, not strings:
    # {claim, path, permalink, present, sha, verified}. The claim is the part
    # that names what was shown to exist; a `present: false` record is evidence
    # the claim is FALSE, so it must not read as a capability.
    for cv in (card.get('capabilities_verified') or []):
        if isinstance(cv, dict):
            if cv.get('present') is False:
                continue
            parts.append(str(cv.get('claim') or ''))
        else:
            parts.append(str(cv))
    return ' '.join(parts)


def _definitive(card: dict, by_name: dict) -> tuple[dict, str | None]:
    """Follow a supersede pointer to the version actually in use, if there is one."""
    pref = card.get('preference') or {}
    for field in ('definitive_on_aurora', 'definitive', 'use_instead'):
        target = pref.get(field)
        if target and target != card.get('name'):
            better = by_name.get(target)
            if better is not None:
                return better, target
            # The pointer names something not in this corpus. That is worth
            # surfacing: it is a dangling reference, not a silent pass-through.
            return card, f'{target} (NOT IN CORPUS)'
    return card, None


def readiness(card: dict, machine: str = 'aurora') -> tuple[str, str]:
    """(state, detail). State is one of ready / caveat / unusable."""
    p = (card.get('platforms') or {}).get(machine) or {}
    if (p.get('trust') or '') == 'do_not_use':
        return 'unusable', 'trust=do_not_use: ' + (p.get('trust_why') or 'output not usable')
    if p.get('blocked'):
        kind = p.get('blocked_kind') or 'failed'
        return ('caveat' if kind == 'not_tried' else 'unusable',
                f'blocked[{kind}]: ' + (p.get('blocked') or '')[:80])
    v = p.get('verified_on') or {}
    if not v.get('tier'):
        return 'caveat', f'never verified on {machine}'
    w = p.get('weights') or {}
    if w.get('required') is True and not (w.get('local_path') or w.get('download')):
        return 'caveat', 'weights required but no source recorded'
    if w.get('required') is None:
        return 'caveat', f"tier {v['tier']}, but weights NOT ASSESSED"
    return 'ready', f"tier {v['tier']} on {machine}"


def route(corpus: list[dict], prompt: str, machine: str = 'aurora',
          limit: int = 12, include_unusable: bool = False) -> dict[str, Any]:
    """Select skills for `prompt`, accounting for every card considered."""
    by_name = {c.get('name'): c for c in corpus if c.get('name')}
    by_key = {c.get('key'): c for c in corpus if c.get('key')}
    pw = _words(prompt)
    asked = {cap for cap, terms in CAPABILITY_TERMS.items()
             if any(_has_term(prompt, t) for t in terms)}

    selected: list[dict] = []
    rejected: list[dict] = []
    seen_keys: set[str] = set()
    providers: dict[str, list[str]] = {cap: [] for cap in asked}

    for card in corpus:
        key = card.get('key')
        text = _card_text(card)
        overlap = _overlap(pw, text)
        caps = {cap for cap, terms in CAPABILITY_TERMS.items()
                if any(_has_term(text, t) for t in terms)}
        hit_caps = caps & asked

        if not overlap and not hit_caps:
            rejected.append({'key': key, 'name': card.get('name'),
                             'reason': 'no term in common with the prompt'})
            continue

        declared = _declared_text(card)
        strong_caps = {cap for cap in hit_caps
                       if any(_has_term(declared, t) for t in CAPABILITY_TERMS[cap])}
        weak_caps = hit_caps - strong_caps

        target, substituted = _definitive(card, by_name)
        state, detail = readiness(target, machine)
        # ONLY a declared capability counts as providing one. A prose mention
        # must not be able to close a gap.
        for cap in strong_caps:
            providers[cap].append(target.get('name'))

        if state == 'unusable' and not include_unusable:
            rejected.append({'key': key, 'name': card.get('name'),
                             'reason': f'matched, but {detail}'})
            continue

        tkey = target.get('key')
        if tkey in seen_keys:
            rejected.append({'key': key, 'name': card.get('name'),
                             'reason': f"duplicate of already-selected {target.get('name')}"})
            continue
        seen_keys.add(tkey)

        selected.append({
            'key': tkey, 'name': target.get('name'),
            'matched_words': sorted(overlap),
            'matched_capabilities': sorted(strong_caps),
            'unconfirmed_capabilities': sorted(weak_caps),
            'unconfirmed_note': ('mentions ' + ', '.join(sorted(weak_caps)) +
                                 ' in prose but does not declare it as a capability; '
                                 'the mention may be a comparison, an input it '
                                 'consumes, or an alternative it replaces')
                                if weak_caps else None,
            'state': state, 'detail': detail,
            'substituted_from': card.get('name') if substituted else None,
            'substitution_note': (f"matched on {card.get('name')!r}, which is superseded; "
                                  f'using {substituted!r}') if substituted else None,
            # Rank: capability hits are stronger evidence than loose word overlap.
            # Declared capability outweighs a prose mention by design: the prose
            # mention is exactly the signal that ranked westpa above chai-lab.
            '_score': (len(strong_caps) * 100 + len(weak_caps) * 2 + len(overlap),
                       state == 'ready'),
        })

    # Same TOOL under two keys. The corpus holds several cards per tool (forks,
    # provenance copies) and not every pair carries a supersede pointer, so
    # key-dedup alone returned `chai-lab` twice. Deduping first-wins was worse:
    # it kept whichever card the corpus happened to list first, which reported a
    # tier-3 tile-verified tool as "never verified on aurora". Pick the
    # best-evidenced card for each name, and say why the other went.
    _RANK = {'ready': 2, 'caveat': 1, 'unusable': 0}

    def _evidence(entry: dict) -> tuple:
        card = by_key.get(entry['key']) or {}
        p = (card.get('platforms') or {}).get(machine) or {}
        tier = (p.get('verified_on') or {}).get('tier') or 0
        return (_RANK.get(entry['state'], 0), tier)

    best: dict[str, dict] = {}
    for entry in selected:
        nm = (entry['name'] or '').lower()
        if nm not in best or _evidence(entry) > _evidence(best[nm]):
            loser = best.get(nm)
            best[nm] = entry
            if loser is not None:
                rejected.append({
                    'key': loser['key'], 'name': loser['name'],
                    'reason': f"another card for {entry['name']} carries stronger evidence "
                              f"({entry['state']}, {entry['detail']}); no supersede pointer "
                              f"distinguishes them -- curate one as definitive"})
        elif entry is not best[nm]:
            rejected.append({
                'key': entry['key'], 'name': entry['name'],
                'reason': f"another card for {best[nm]['name']} carries stronger evidence "
                          f"({best[nm]['state']}, {best[nm]['detail']}); no supersede pointer "
                          f"distinguishes them -- curate one as definitive"})
    selected = list(best.values())
    selected.sort(key=lambda r: r['_score'], reverse=True)
    over = selected[limit:]
    selected = selected[:limit]
    for r in over:
        rejected.append({'key': r['key'], 'name': r['name'],
                         'reason': f'ranked below the top {limit}'})
    for r in selected:
        r.pop('_score', None)

    gaps = sorted(cap for cap in asked if not providers.get(cap))
    mentioned_only = {cap: sorted({s['name'] for s in selected
                                   if cap in s['unconfirmed_capabilities']})
                      for cap in gaps}
    mentioned_only = {k: v for k, v in mentioned_only.items() if v}
    return {
        'prompt': prompt,
        'machine': machine,
        'considered': len(corpus),
        'selected': selected,
        'rejected': rejected,
        'asked_capabilities': sorted(asked),
        'gaps': gaps,
        'gap_note': ('No card in this corpus provides: ' + ', '.join(gaps) +
                     '. Returning a near-match for a capability nobody has is worse '
                     'than returning nothing, so these are reported, not filled.')
                    if gaps else '',
        # Stated, not assumed: ordering is NOT a pipeline.
        'gap_mentioned_only': mentioned_only,
        'gap_mentioned_note': ('These cards MENTION a gap capability without declaring it, '
                               'and are not providers of it: '
                               + '; '.join(f'{k}: {", ".join(v)}' for k, v in mentioned_only.items()))
                              if mentioned_only else '',
        'chaining': 'unavailable: consumes/produces are unpopulated across this corpus, '
                    'so this is a ranked SET, not an ordered pipeline',
    }


def reconciles(result: dict) -> bool:
    """Every considered card left in exactly one bucket. The check the pack build lacked."""
    return len(result['selected']) + len(result['rejected']) == result['considered']
