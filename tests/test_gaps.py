"""Tests for gap requests. The discipline under test: a wish is not an install."""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from repoagent import gaps


def test_a_request_needs_a_requester():
    """An unattributed request cannot be prioritised -- same rule as a review."""
    try:
        gaps.request('membrane', requester='')
    except ValueError as e:
        assert 'requester' in str(e)
    else:
        raise AssertionError('accepted an unattributed request')


def test_request_starts_with_nothing_installed():
    r = gaps.request('efficacy', 'avasan', prompt='GLP1R agonist', why='no cAMP predictor')
    assert r['state'] == 'requested'
    assert r['candidate'] is None, 'a request must not imply a candidate'
    assert r['installed'] is None, 'a request must not imply an install'
    # True with route present, None without it -- never False, which would
    # claim the vocabulary was checked and the term was absent.
    assert r['known_vocabulary'] in (True, None)


def test_unknown_capability_is_accepted_but_flagged():
    r = gaps.request('cryoem-refinement', 'avasan')
    assert r['state'] == 'requested'
    if gaps.CAPABILITY_TERMS:
        assert r['known_vocabulary'] is False
        assert 'cryoem-refinement' in gaps.summarize([r])['unknown_vocabulary']
    else:
        # No vocabulary to check against: must read as "not checked", not "unknown".
        assert r['known_vocabulary'] is None
        assert gaps.summarize([r])['unknown_vocabulary'] == []


def test_a_candidate_is_a_pointer_not_a_recipe():
    r = gaps.propose(gaps.request('membrane', 'avasan'),
                     'github.com/some/packmol-memgen', by='avasan')
    assert r['state'] == 'candidate'
    assert r['installed'] is None, 'proposing must not imply installing'
    assert 'requires a human' in r['candidate']['promote_blocked_because']


def test_cannot_record_an_install_without_a_candidate():
    """Otherwise 'installed' names nothing: what was installed is unknown."""
    try:
        gaps.record_install(gaps.request('membrane', 'avasan'), by='avasan',
                            machine='aurora', evidence='job 123')
    except ValueError as e:
        assert 'candidate' in str(e)
    else:
        raise AssertionError('recorded an install with no candidate')


def test_an_install_record_needs_evidence():
    r = gaps.propose(gaps.request('membrane', 'avasan'), 'github.com/a/b', by='avasan')
    try:
        gaps.record_install(r, by='avasan', machine='aurora', evidence='')
    except ValueError as e:
        assert 'evidence' in str(e)
    else:
        raise AssertionError('recorded an install with no evidence')


def test_a_failed_install_does_not_become_installed():
    r = gaps.propose(gaps.request('membrane', 'avasan'), 'github.com/a/b', by='avasan')
    r = gaps.record_install(r, by='avasan', machine='aurora', evidence='job 9216736',
                            succeeded=False, detail='cmake could not find MPI')
    assert r['state'] == 'candidate', 'a failed install must not read as installed'
    assert r['installed']['succeeded'] is False


def test_installing_is_not_verifying():
    r = gaps.propose(gaps.request('membrane', 'avasan'), 'github.com/a/b', by='avasan')
    r = gaps.record_install(r, by='avasan', machine='aurora', evidence='job 1',
                            import_module='packmol_memgen')
    assert r['state'] == 'installed'
    assert 'not a verification' in r['installed']['note']


def test_a_rejection_needs_a_reason():
    try:
        gaps.reject(gaps.request('membrane', 'avasan'), by='avasan', why='')
    except ValueError as e:
        assert 'reason' in str(e)
    else:
        raise AssertionError('rejected without a reason')


def test_history_records_each_transition():
    r = gaps.request('membrane', 'avasan')
    r = gaps.propose(r, 'github.com/a/b', by='avasan')
    r = gaps.record_install(r, by='avasan', machine='aurora', evidence='job 1')
    states = [h['state'] for h in r['history']]
    assert states == ['requested', 'candidate', 'installed'], states



def test_anyone_can_propose_for_someone_elses_request():
    """A person asks for a capability; an AGENT finds a candidate for it.

    That is the main intended flow, and it was impossible: the propose branch
    filtered requests by `requester == --by`, so `gap request X --by human` then
    `gap propose X --by claude` answered "no request for X" while `gap list`
    showed it. --by on propose names the PROPOSER; it is not a filter.
    """
    req = gaps.request('macrocyclisation', requester='human-asker',
                       why='nothing here closes a peptide ring')
    assert req['requester'] == 'human-asker'
    out = gaps.propose(req, origin='github.com/example/cyclicpep', by='claude',
                       rationale='implements it with a published benchmark')
    assert out['candidate']['proposed_by'] == 'claude', \
        'the proposer is recorded as the proposer'
    assert out['requester'] == 'human-asker', \
        'and the original requester is NOT overwritten by the proposer'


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
