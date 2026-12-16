"""Tests for route(). Each case is a bug that really happened, not a hypothetical."""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from repoagent import cards, route


def _card(name, capability='', **kw):
    c = cards.new_card('git', name, f'github.com/x/{name}')
    c['name'] = name
    c['capability'] = capability
    c['key'] = f'git:github.com/x/{name}'
    for k, v in kw.items():
        c[k] = v
    return c


def _plat(tier=3, **kw):
    p = cards.platform_entry()
    if tier:
        p['verified_on'] = {'tier': tier, 'machine_class': 'aurora'}
    p['weights'] = {'required': False}
    p.update(kw)
    return {'aurora': p}


def test_every_card_is_accounted_for():
    """The ready-pack bug: 17 of 38 cards vanished with no reason given."""
    corpus = [_card(f'tool{i}', 'folding', platforms=_plat()) for i in range(5)]
    corpus += [_card(f'other{i}', 'unrelated widget', platforms=_plat()) for i in range(5)]
    r = route.route(corpus, 'fold a protein structure')
    assert route.reconciles(r), (len(r['selected']), len(r['rejected']), r['considered'])
    assert all(x['reason'] for x in r['rejected']), 'a rejection without a reason is a silent drop'


def test_superseded_card_redirects_to_the_version_in_use():
    """The chai-lab case: matching the provenance card installs the wrong fork."""
    good = _card('msinclair-py-chai-lab', 'cofolding of protein complexes', platforms=_plat())
    old = _card('chai-lab', 'cofolding of protein complexes', platforms=_plat(),
                preference={'definitive_on_aurora': 'msinclair-py-chai-lab'})
    r = route.route([old, good], 'cofold a complex')
    names = [s['name'] for s in r['selected']]
    assert 'msinclair-py-chai-lab' in names
    assert 'chai-lab' not in names, 'returned the provenance card'
    sub = [s for s in r['selected'] if s['substituted_from']]
    assert sub and 'superseded' in sub[0]['substitution_note']


def test_a_dangling_supersede_pointer_is_surfaced():
    old = _card('chai-lab', 'cofolding', platforms=_plat(),
                preference={'definitive_on_aurora': 'does-not-exist'})
    r = route.route([old], 'cofold')
    assert any('NOT IN CORPUS' in (s.get('substitution_note') or '') for s in r['selected'])


def test_do_not_use_is_never_selected():
    bad = _card('half-trained-generator', 'generate ligand sequences',
                platforms=_plat(trust='do_not_use', trust_why='model is not fully trained'))
    r = route.route([bad], 'generate ligand sequences')
    assert r['selected'] == []
    assert 'do_not_use' in r['rejected'][0]['reason']


def test_blocked_not_tried_is_a_caveat_not_an_exclusion():
    """blocked_kind matters: 'nobody ran it' is not 'it is broken'."""
    nt = _card('unrun', 'folding', platforms=_plat(blocked='never attempted',
                                                   blocked_kind='not_tried'))
    br = _card('broken', 'folding', platforms=_plat(blocked='segfaults',
                                                    blocked_kind='failed'))
    r = route.route([nt, br], 'folding')
    assert [s['name'] for s in r['selected']] == ['unrun']
    assert any(x['name'] == 'broken' for x in r['rejected'])


def test_word_boundary_matching_only():
    """`camp` must not match `campaign`; `popc` must not match `popcornn`."""
    c1 = _card('campaign-manager', 'runs a campaign of jobs', platforms=_plat())
    c2 = _card('popcornn', 'popcornn reaction paths', platforms=_plat())
    r = route.route([c1, c2], 'cAMP signalling and POPC bilayers')
    assert r['selected'] == [], [s['name'] for s in r['selected']]
    assert set(r['gaps']) >= {'efficacy', 'membrane'}


def test_gaps_are_named_rather_than_filled():
    """GLP1R: no efficacy predictor exists, and the nearest match is not an answer."""
    folder = _card('a-folder', 'structure prediction', platforms=_plat())
    r = route.route([folder], 'design a GLP1R agonist and predict cAMP efficacy')
    assert 'efficacy' in r['gaps']
    assert 'efficacy' in r['gap_note']


def test_no_pipeline_is_implied():
    r = route.route([_card('x', 'folding', platforms=_plat())], 'fold')
    assert 'not an ordered pipeline' in r['chaining']


def test_unassessed_weights_are_a_caveat_not_ready():
    """None means NOT ASSESSED and must not read as 'no weights needed'."""
    c = _card('maybe', 'folding')
    p = cards.platform_entry()
    p['verified_on'] = {'tier': 3}
    p['weights'] = {'required': None}
    c['platforms'] = {'aurora': p}
    r = route.route([c], 'folding')
    assert r['selected'][0]['state'] == 'caveat'
    assert 'NOT ASSESSED' in r['selected'][0]['detail']


def test_a_prose_mention_cannot_close_a_gap():
    """The westpa case: it MENTIONS efficacy in a comparison and provides none.

    Before this split, that mention made `efficacy` disappear from `gaps`, which
    is the single most harmful thing this function can do -- a hand audit had
    established the corpus has no efficacy predictor at all.
    """
    c = _card('kinetics-tool',
              capability='weighted ensemble kinetics and residence time',
              platforms=_plat())
    # The mention lives in prose the curator did not declare as a capability.
    c['task_phrasings'] = ['residence time predicts efficacy better than affinity']
    r = route.route([c], 'predict agonist efficacy')
    assert 'efficacy' in r['gaps'], 'a prose mention closed a real gap'
    sel = r['selected'][0]
    assert 'efficacy' in sel['unconfirmed_capabilities']
    assert 'efficacy' not in sel['matched_capabilities']
    assert 'comparison' in sel['unconfirmed_note']
    assert r['gap_mentioned_only']['efficacy'] == ['kinetics-tool']


def test_declared_capability_outranks_a_prose_mention():
    """chai-lab must beat a tool that merely says 'instead of a co-fold score'."""
    real = _card('a-cofolder', capability='structure prediction and cofolding of complexes',
                 platforms=_plat())
    fake = _card('an-alternative', capability='weighted ensemble sampling', platforms=_plat())
    fake['task_phrasings'] = ['instead of a single static co-fold score']
    r = route.route([fake, real], 'cofold a complex')
    assert [s['name'] for s in r['selected']][0] == 'a-cofolder', \
        [s['name'] for s in r['selected']]


def test_the_same_tool_is_not_offered_twice():
    """Two chai-lab cards with no supersede pointer both reached the result."""
    a = _card('chai-lab', capability='cofolding of complexes', platforms=_plat())
    b = _card('chai-lab', capability='cofolding of complexes', platforms=_plat())
    b['key'] = 'git:github.com/other/chai-lab'
    r = route.route([a, b], 'cofold a complex')
    names = [s['name'] for s in r['selected']]
    assert names.count('chai-lab') == 1, names
    assert any('definitive' in x['reason'] for x in r['rejected'])


def test_dedup_keeps_the_best_evidenced_card_not_the_first():
    """Deduping first-wins reported a tier-3 tile-verified chai-lab as unverified."""
    weak = _card('chai-lab', capability='cofolding of complexes', platforms=_plat(tier=None))
    weak['key'] = 'git:github.com/a/chai-lab'
    strong = _card('chai-lab', capability='cofolding of complexes', platforms=_plat(tier=3))
    strong['key'] = 'git:github.com/b/chai-lab'
    # Weak first, so first-wins would pick it.
    r = route.route([weak, strong], 'cofold a complex')
    sel = [s for s in r['selected'] if s['name'] == 'chai-lab']
    assert len(sel) == 1, sel
    assert sel[0]['state'] == 'ready', sel[0]
    assert sel[0]['key'] == 'git:github.com/b/chai-lab'
    assert any('stronger evidence' in x['reason'] for x in r['rejected'])


if __name__ == '__main__':
    fns = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
    bad = 0
    for fn in fns:
        try:
            fn(); print(f'  PASS {fn.__name__}')
        except AssertionError as e:
            bad += 1; print(f'  FAIL {fn.__name__}: {e}')
    print(f'{len(fns) - bad}/{len(fns)} passed')
    sys.exit(1 if bad else 0)
