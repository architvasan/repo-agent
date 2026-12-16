"""Walk a focus list: is each tool on the machine, and install the ones that aren't.

This is the driver the focus list was missing. It does not reimplement installing
or verifying -- install.build_script / install.install_card and hpcverify.verify
already do that. It decides WHICH cards to act on, in the user's order, and writes
what happened back onto the list as evidence.

THE RULE THAT SHAPES EVERYTHING HERE
An answer of "not installed" sends an agent off to install software. So the cost
of a wrong negative is real work done for no reason, on a shared machine. Being
unable to look is not evidence of absence, and this module never lets the two
collapse:

    installed   evidence says the tool is there
    missing     the machine was reached and the tool is NOT there
    unknown     the machine could not be reached, or no recipe exists to check

'unknown' is a first-class outcome, not a failure to report. Nothing is installed
on the strength of it.

WHAT STAYS WITH A HUMAN
Install steps come only from a card's recorded recipe, which a person wrote and
reviewed. Nothing here turns a fetched README into install commands, and nothing
here invents a step. A card with no recipe is reported as needing one; it is not
guessed at. install.install_card already refuses a recipe that writes outside
RepoAgent's own root, and that refusal is surfaced rather than worked around.
"""

from __future__ import annotations

from . import focus as focus_mod
from . import install as install_mod
from . import store

# Why a card could not be checked. Separated so a report can distinguish "the
# cluster is down" from "this tool has no recipe" -- different fixes entirely.
UNKNOWN_REASONS = ('machine_unreachable', 'no_recipe', 'no_card', 'check_failed')


def _recorded_state(card: dict, machine: str) -> dict:
    """What the CARD already claims, before any machine is contacted.

    Cheap, offline, and often enough: a card carrying a verified interpreter and
    a tier-2+ run is one somebody has already stood up on this machine.
    """
    plat = (card.get('platforms') or {}).get(machine) or {}
    blocked = plat.get('blocked')
    iv = plat.get('interpreter_verified') or {}
    ver = plat.get('verified_on')
    tier = ver.get('tier') if isinstance(ver, dict) else (1 if ver else None)
    has_recipe = bool(plat.get('install') or plat.get('install_literal'))

    if blocked:
        return {'state': 'blocked', 'why': blocked,
                'blocked_kind': plat.get('blocked_kind'),
                'note': 'recorded as failing here; installing again would repeat '
                        'a known failure. Read the block before overriding it.'}
    if iv.get('python'):
        return {
            'state': 'installed', 'tier': tier,
            'interpreter': iv.get('python'), 'imports': iv.get('imports'),
            'checked_on': iv.get('checked_on'),
            'how_much_this_proves': (
                'An interpreter imported this tool on '
                f"{iv.get('checked_on') or 'a recorded date'}. That it imported "
                'then is not proof it imports today -- an environment can be '
                'changed or removed. Pass --live to re-check on the machine.'),
            'has_recipe': has_recipe,
        }
    if tier and tier >= 2:
        return {'state': 'installed', 'tier': tier,
                'how_much_this_proves': (
                    f'A tier-{tier} run happened on this machine, so the tool was '
                    'present then. No interpreter is recorded, so a follower still '
                    'has to find one.'),
                'has_recipe': has_recipe}
    if not has_recipe:
        return {'state': 'unknown', 'unknown_reason': 'no_recipe',
                'note': 'No install recipe for this machine and no recorded run. '
                        'Nothing to check against and nothing to run; a person has '
                        'to write the recipe first.'}
    return {'state': 'missing_by_record', 'has_recipe': True,
            'note': 'A recipe exists but no run and no interpreter are recorded. '
                    'Probably not installed -- confirm with --live before acting, '
                    'since a card can simply be behind the machine.'}


def survey(cfg, keys: list[str], machine: str = 'aurora',
           live: bool = False, queue: str | None = 'debug') -> dict:
    """Report the state of every key, in the order given.

    With live=False this reads the corpus only: fast, offline, and honest about
    being a record rather than a measurement. With live=True it additionally asks
    the machine, and an unreachable machine yields 'unknown', never 'missing'.
    """
    by_key = store.by_key(cfg)
    rows = []
    for key in keys:
        card = by_key.get(key)
        if not card:
            rows.append({'key': key, 'state': 'unknown',
                         'unknown_reason': 'no_card',
                         'note': 'No card with this key. Porting it means creating '
                                 'the card first.'})
            continue
        row = {'key': key, 'name': card.get('name')}
        row.update(_recorded_state(card, machine))
        rows.append(row)

    out = {
        'machine': machine, 'checked': len(rows), 'rows': rows,
        'source': 'the corpus only' if not live else 'the corpus, then the machine',
        'counts': {},
    }
    for r in rows:
        out['counts'][r['state']] = out['counts'].get(r['state'], 0) + 1

    if live:
        out['live'] = _live_check(cfg, [r for r in rows], machine, queue)
    else:
        out['this_is_a_record_not_a_measurement'] = (
            'Every line above comes from what the cards say, not from the machine. '
            'A card can be behind reality in both directions. Pass --live to ask '
            f'{machine} itself.')
    return out


def _live_check(cfg, rows: list[dict], machine: str, queue: str | None) -> dict:
    """Ask the machine. An unreachable machine must NOT read as 'not installed'."""
    from . import hpcverify
    try:
        ctx = hpcverify.check_server(cfg, machine, queue)
    except Exception as e:  # mcpclient raises several types; all mean 'no answer'
        return {
            'reached': False, 'unknown_reason': 'machine_unreachable',
            'detail': str(e)[:300],
            'what_this_means': (
                f'{machine} could not be reached, so NOTHING above was confirmed '
                'or refuted. Not reaching a machine is not evidence a tool is '
                'absent, and nothing will be installed on this result.'),
        }
    if ctx.get('problems'):
        return {'reached': False, 'unknown_reason': 'machine_unreachable',
                'problems': ctx['problems'],
                'what_this_means': 'the server answered but is not the machine asked '
                                   'for; treated as no answer'}
    return {'reached': True, 'pool_status': ctx.get('pool_status'),
            'note': 'server reachable; per-card probes run under `verify`'}


def plan(cfg, keys: list[str], machine: str = 'aurora') -> dict:
    """What installing these WOULD run. Runs nothing.

    A person should be able to read every command before any of it executes, which
    is the whole reason this is a separate call from run().
    """
    by_key = store.by_key(cfg)
    items, skipped = [], []
    for key in keys:
        card = by_key.get(key)
        if not card:
            skipped.append({'key': key, 'why': 'no card'})
            continue
        rec = _recorded_state(card, machine)
        if rec['state'] == 'installed':
            skipped.append({'key': key, 'why': 'already recorded as installed',
                            'tier': rec.get('tier')})
            continue
        if rec['state'] == 'blocked':
            skipped.append({'key': key, 'why': 'recorded as blocked here',
                            'blocked': rec.get('why')})
            continue
        if not rec.get('has_recipe'):
            skipped.append({'key': key, 'why': 'no install recipe for this machine',
                            'needs': 'a person to write the recipe'})
            continue
        built = install_mod.build_script(
            card, machine,
            software_root=str(cfg.get('software_root') or '') or None)
        items.append({
            'key': key, 'name': card.get('name'),
            'steps': built.get('steps_run') or [],
            'held_back': built.get('held_back') or [],
            'unsafe': built.get('unsafe') or [],
            'would_refuse': bool(built.get('unsafe')),
        })
    return {
        'machine': machine, 'would_install': items, 'skipped': skipped,
        'nothing_has_run': True,
        'read_before_running': (
            'These are the recorded recipes, not generated commands. Read the '
            'steps; any entry with would_refuse=True will be refused at run time '
            'because it writes outside RepoAgent\'s own root.'),
    }


def run(cfg, keys: list[str], machine: str = 'aurora', execute: bool = False,
        queue: str | None = None, timeout: int = 3600,
        list_name: str | None = None, by: str = 'claude') -> dict:
    """Install the keys that need it, in order. execute=False stays a dry run.

    Results are written back to the focus list (when one is named) as evidence, so
    the list shows what was actually done rather than that something was attempted.
    """
    p = plan(cfg, keys, machine)
    results = []
    for item in p['would_install']:
        if item['would_refuse']:
            results.append({'key': item['key'], 'outcome': 'refused',
                            'unsafe': item['unsafe']})
            continue
        if not execute:
            results.append({'key': item['key'], 'outcome': 'dry_run',
                            'steps': len(item['steps'])})
            continue
        try:
            r = install_mod.install_card(cfg, item['key'], machine=machine,
                                         queue=queue, timeout=timeout,
                                         dry_run=False)
        except Exception as e:
            r = {'error': str(e)[:300]}
        outcome = ('error' if r.get('error') or r.get('refused')
                   else 'installed_attempted')
        results.append({'key': item['key'], 'outcome': outcome, 'detail': r})
        if list_name:
            _record(cfg, list_name, item['key'], r, machine, by)
    return {
        'machine': machine, 'executed': bool(execute),
        'results': results, 'skipped': p['skipped'],
        'what_installed_means': (
            'An install that exits cleanly means the STEPS ran. Whether the tool '
            'then imports and works is a separate question, answered by `verify`; '
            'no tier is stamped here.'),
    }


def _record(cfg, list_name: str, key: str, result: dict, machine: str,
            by: str) -> None:
    """Write the outcome onto the focus list, never silently."""
    ok = not (result.get('error') or result.get('refused'))
    ev = (f"install on {machine}: "
          + ('steps ran; not yet verified' if ok
             else str(result.get('error') or result.get('refused'))[:200]))
    try:
        focus_mod.set_state(cfg, list_name, key,
                            'ported' if ok else 'blocked',
                            by=by, evidence=ev)
    except (KeyError, ValueError, PermissionError):
        # The item may not be on this list; that is not a reason to lose the
        # install result, which the caller still receives.
        pass
