"""The ground contract: JSON in, JSON out, stdlib only.

Every other surface - the skill emitter, the MCP server, the dashboard - is a
thin adapter over these subcommands. This is the shape literature_dive.py has and
the reason it is the most reusable seam in PaperAgent.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
from pathlib import Path

from . import api as api_mod, campaigns as campaigns_mod, cards, install as install_mod, servers as servers_mod, \
    subjects as subjects_mod, tokens as tokens_mod, config, docs as docs_mod, drift, emit, gh, hpcverify, index, retrieve, store, usagelog
from . import focus as focus_mod
from . import provision as provision_mod
from . import sources


def _out(obj, pretty=True) -> int:
    json.dump(obj, sys.stdout, indent=2 if pretty else None, sort_keys=True,
              default=str)
    sys.stdout.write('\n')
    return 0


def _resolve(cfg, ident: str) -> dict | None:
    """Accept a card key, a bare origin, or owner/repo."""
    c = store.get(cfg, ident)
    if c:
        return c
    o = cards.norm_origin(ident)
    for cand in (f'git:{o}', f'git:github.com/{o}'):
        c = store.get(cfg, cand)
        if c:
            return c
    return None


def cmd_config(cfg, a):
    if a.env:
        sys.stdout.write(cfg.as_exports() + '\n')
        return 0
    return _out({k: str(v) if isinstance(v, Path) else v
                 for k, v in cfg.items()})


def cmd_sources(cfg, a):
    sources.load_all()
    return _out({'sources': sources.describe()})


def cmd_seed(cfg, a):
    sources.load_all()
    names = sources.names() if a.source == 'all' else [a.source]
    names = [n for n in names if n != 'github']   # live source is not a seeder
    report = {}
    for n in names:
        fn = sources.get(n)
        kw = {}
        if n == 'clones':
            kw['resolve_forks'] = a.resolve_forks
        if n == 'kg' and a.limit:
            kw['limit'] = a.limit
        got = fn(cfg, **kw)
        res = store.upsert(cfg, got, source=n)
        report[n] = {'fetched': len(got), 'added': res['added'],
                     'updated': res['updated']}
    report['stats'] = store.stats(cfg)
    return _out(report)


def cmd_pin(cfg, a):
    from .sources import github as ghs
    targets = ([_resolve(cfg, a.target)] if a.target
               else [c for c in store.read_cards(cfg)
                     if (c.get('origin') or '').startswith('github.com/')
                     and not c.get('head_sha')])
    targets = [t for t in targets if t]
    if a.limit:
        targets = targets[:a.limit]
    done, errs = [], []
    for c in targets:
        out = ghs.pin_card(cfg, c)
        if out.get('pin_error'):
            errs.append({'key': c['key'], 'error': out['pin_error']})
            continue
        store.upsert(cfg, [out])
        done.append({'key': out['key'], 'head_sha': out['head_sha'],
                     'renamed_from': out.get('renamed_from'),
                     'archived': out.get('archived')})
    return _out({'pinned': done, 'errors': errs, 'count': len(done)})


def cmd_verify(cfg, a):
    c = _resolve(cfg, a.target)
    if not c:
        return _out({'ok': False, 'error': f'no card {a.target!r}'})
    origin = c.get('origin') or ''
    if not origin.startswith('github.com/'):
        return _out({'ok': False, 'error': 'not a github origin'})
    repo = origin.split('github.com/', 1)[1]
    ref = c.get('pinned_sha') or c.get('head_sha')
    if not ref:
        return _out({'ok': False, 'error': 'pin the card first (repoagent pin)'})
    terms = [t.strip() for t in (a.terms or '').split(',') if t.strip()]
    if not terms:
        return _out({'ok': False, 'error': '--terms is required'})
    res = gh.verify_terms(cfg, repo, terms, ref)
    for r in res:
        r['verified'] = cards.today()
    existing = {v['claim']: v for v in (c.get('capabilities_verified') or [])}
    for r in res:
        existing[r['claim']] = r
    upd = {'kind': c['kind'], 'origin': c['origin'], 'key': c['key'],
           'capabilities_verified': list(existing.values()),
           'pinned_sha': ref, 'pinned_verified': cards.today()}
    store.upsert(cfg, [upd])
    return _out({'ok': True, 'repo': repo, 'sha': ref, 'results': res})


def cmd_docs(cfg, a):
    targets = ([_resolve(cfg, a.target)] if a.target
               else [c for c in store.read_cards(cfg)
                     if not (c.get('docs') or {}).get('readme')])
    targets = [t for t in targets if t]
    if a.local_only:
        targets = [c for c in targets
                   if (c.get('local') or {}).get('canonical_path')]
    if a.limit:
        targets = targets[:a.limit]
    done, miss = [], []
    for c in targets:
        out = docs_mod.ingest(cfg, c, prefer=a.prefer)
        if (out.get('docs') or {}).get('readme'):
            store.upsert(cfg, [out])
            done.append({'key': out['key'],
                         'from': out['docs'].get('origin_of_docs'),
                         'chars': len(out['docs']['readme']),
                         'doc_files': len(out['docs'].get('doc_paths') or [])})
        else:
            miss.append(c['key'])
    return _out({'ingested': done, 'no_readme': miss, 'count': len(done)})


def cmd_find(cfg, a):
    return _out(retrieve.find(cfg, a.task, limit=a.limit, agent=a.agent,
                              allow_live=not a.no_live))


def cmd_serve(cfg, a):
    res = retrieve.serve(cfg, a.key, agent=a.agent, task=a.task or '')
    if a.raw and res.get('ok'):
        sys.stdout.write(res['skill'])
        return 0
    return _out(res)


def cmd_emit(cfg, a):
    # Disambiguate against the WHOLE corpus, not just the targets: emitting one
    # card must give it the same directory name a full emit would, or a single
    # re-emit silently reintroduces the collision it was meant to fix.
    everything = store.read_cards(cfg)
    targets = ([_resolve(cfg, a.target)] if a.target else everything)
    targets = [t for t in targets if t]
    if a.only_pinned:
        targets = [c for c in targets if c.get('pinned_sha')]
    elif not a.target and not a.all:
        # Default to cards that are actually curated. Emitting the whole corpus
        # writes hundreds of near-empty skills (`linux`, `numpy`, `unknown`) into
        # a directory that is also on loam's skills_dirs, burying the real ones.
        targets = [c for c in targets if c.get('platforms') or c.get('pinned_sha')]
    if a.limit:
        targets = targets[:a.limit]
    written, problems = [], []
    for c in targets:
        r = emit.write(cfg, c, out_dir=a.out, corpus=everything)
        written.append(r['path'])
        if r['lint_problems']:
            problems.append({'key': c['key'], 'problems': r['lint_problems']})
    import collections
    dirs = collections.Counter(pathlib.Path(w).parent.name for w in written)
    return _out({'written': len(written), 'out_dir': str(a.out or cfg.skills_out_dir),
                 'collisions': {d: n for d, n in dirs.items() if n > 1},
                 'lint_problems': problems,
                 'hint': 'point loam at this root with skills_dirs: [<out_dir>], '
                         'and symlink it into ~/.claude/skills/ for Claude Code',
                 'paths': written[:20]})


def cmd_drift(cfg, a):
    return _out(drift.sweep(cfg, limit=a.limit, only_stale=not a.all,
                            only_pinned=a.only_pinned))


def cmd_board(cfg, a):
    b = drift.board(cfg)
    if a.counts:
        return _out({k: len(v) for k, v in b.items()})
    return _out(b)


def cmd_pref(cfg, a):
    c = _resolve(cfg, a.target)
    if not c:
        return _out({'ok': False, 'error': f'no card {a.target!r}'})
    pref = dict(c.get('preference') or {})
    if a.clear:
        pref.pop(a.pattern, None)
    else:
        pref[a.pattern] = True
    upd = {'kind': c['kind'], 'origin': c['origin'], 'key': c['key']}
    store.upsert(cfg, [upd])
    with store.corpus_lock(cfg):
        recs = store.read_cards(cfg, c['kind'])
        for r in recs:
            if r['key'] == c['key']:
                r['preference'] = pref
        store._rewrite_kind(cfg, c['kind'], recs)
    return _out({'ok': True, 'key': c['key'], 'preference': pref})


def cmd_platform(cfg, a):
    c = _resolve(cfg, a.target)
    if not c:
        return _out({'ok': False, 'error': f'no card {a.target!r}'})
    entry = cards.platform_entry(
        fork=a.fork,
        modules=[m for m in (a.module or [])],
        env=dict(kv.split('=', 1) for kv in (a.env or []) if '=' in kv),
        install=[i for i in (a.install or [])],
        install_literal=[i for i in (a.install_literal or [])],
        verified_on=(f'{a.name} @ {cards.today()}' if a.verified else None),
        notes=a.notes or '',
        source=a.source or 'manual',
    )
    # Portable form is derived from the literal one when not given explicitly.
    if entry['install_literal'] and not entry['install']:
        entry['install'] = [emit.parameterize(i, cfg) for i in entry['install_literal']]
    upd = {'kind': c['kind'], 'origin': c['origin'], 'key': c['key'],
           'platforms': {a.name: entry}}
    store.upsert(cfg, [upd])
    return _out({'ok': True, 'key': c['key'], 'platform': a.name,
                 'entry': store.get(cfg, c['key'])['platforms'][a.name]})


def cmd_verify_platform(cfg, a):
    keys = list(a.keys or [])
    if a.all_pending or not keys:
        keys = hpcverify.pending(cfg, a.machine)
    if a.limit:
        keys = keys[:a.limit]
    if not keys:
        return _out({'checked': 0, 'note': f'nothing pending for {a.machine}'})
    if a.dry_run:
        rows = []
        for k in keys:
            c = store.get(cfg, k)
            if not c:
                continue
            e = (c.get('platforms') or {}).get(a.machine) or {}
            rows.append({'key': k, 'tool': hpcverify.tool_name(c),
                         'modules': hpcverify.guess_modules(c),
                         'venv_path': hpcverify.venv_root(e),
                         'probe_path': hpcverify.probe_path(cfg, c)})
        return _out({'dry_run': True, 'would_verify': rows, 'machine': a.machine,
                     'queue_required': a.queue, 'tier': a.tier,
                     'mcp_url': cfg.get('mcp_url')})
    res = hpcverify.verify(cfg, keys, machine=a.machine,
                           queue=(None if a.any_queue else a.queue), tier=a.tier,
                           modules=([m.strip() for m in a.module.split(',')]
                                    if a.module else None))
    return _out(res)


def cmd_install_platform(cfg, a):
    keys = list(a.keys) or hpcverify.pending(cfg, a.machine)
    out = []
    for k in keys[:a.limit]:
        out.append(install_mod.install_card(
            cfg, k, machine=a.machine, queue=(None if a.any_queue else a.queue),
            timeout=a.timeout, dry_run=a.dry_run, with_secrets=a.with_secrets))
    return _out({'machine': a.machine, 'count': len(out), 'results': out})


def cmd_api(cfg, a):
    """Read a package's callable surface from its source at the pinned sha."""
    if a.show:
        card = store.get(cfg, a.keys[0]) if a.keys else None
        if not card:
            return _out({'error': 'give a card key with --show'})
        return _out(card.get('api') or {'error': 'not extracted yet'})
    return _out(api_mod.refresh(cfg, keys=a.keys or None, limit=a.limit,
                                max_files=a.max_files, force=a.force))



def cmd_focus(cfg, a):
    """The skills YOU want worked on, in the order you want them.

    Without this, "what next?" gets answered by whoever is at the keyboard, and a
    400-card corpus turns into an agent picking its own targets and reporting
    work nobody asked for.
    """
    keys = [k.strip() for k in (a.add or '').split(',') if k.strip()]
    if a.new:
        return _out(focus_mod.create(cfg, a.new, note=a.note or '',
                                     machine=a.machine or 'aurora',
                                     by=a.by or 'user'))
    if keys:
        if not a.name:
            raise SystemExit('name the focus list to add to')
        corpus_keys = set(store.by_key(cfg).keys())
        return _out(focus_mod.add(cfg, a.name, keys, corpus_keys=corpus_keys,
                                  by=a.by or 'user'))
    if a.state:
        if not (a.name and a.key):
            raise SystemExit('--state needs the list name and --key')
        # --mine marks the caller as the list's OWNER. Only an owner may put an
        # item back to todo or drop it; an agent moving items is not an owner.
        try:
            return _out(focus_mod.set_state(
                cfg, a.name, a.key, a.state, by=a.by or 'claude',
                evidence=a.evidence or '', note=a.note or '',
                actor_is_user=bool(a.mine)))
        except (PermissionError, ValueError, KeyError) as e:
            # A refusal here is a message to a person, not a crash: a traceback
            # buries the one sentence that says what to do instead.
            raise SystemExit(str(e).strip("'").lstrip("'"))
    if a.name and (a.survey or a.plan_install or a.install):
        lst = focus_mod.summary(cfg, a.name)['lists'].get(a.name)
        if not lst:
            raise SystemExit(f'no focus list {a.name!r}')
        # Work only the items still open. An item already ported or dropped is
        # not re-installed just because the list was swept again.
        keys = [i['key'] for i in lst['items']
                if i['state'] in ('todo', 'claimed', 'missing_by_record')]
        if a.survey:
            return _out(provision_mod.survey(cfg, keys, machine=a.machine,
                                             live=bool(a.live)))
        if a.plan_install:
            return _out(provision_mod.plan(cfg, keys, machine=a.machine))
        return _out(provision_mod.run(cfg, keys, machine=a.machine,
                                      execute=bool(a.execute), queue=a.queue,
                                      list_name=a.name, by=a.by or 'claude'))
    if a.name and a.next:
        return _out(focus_mod.next_up(cfg, a.name, limit=int(a.limit or 5)))
    return _out(focus_mod.summary(cfg, a.name))

def cmd_campaign(cfg, a):
    """Campaign-scoped skills: name the tools, export only those."""
    if a.new:
        if not a.destination:
            raise SystemExit('--destination is required with --new')
        return _out(campaigns_mod.add(
            cfg, a.new, destination=a.destination, description=a.description or '',
            members=[x.strip() for x in (a.members or '').split(',') if x.strip()],
            subjects=[x.strip() for x in (a.subjects or '').split(',') if x.strip()],
            require_verified=not a.allow_unverified))
    if a.name and a.emit:
        return _out(campaigns_mod.emit_campaign(
            cfg, a.name, allow_unverified=a.allow_unverified, dry_run=a.dry_run))
    if a.name:
        r = campaigns_mod.resolve(cfg, a.name)
        return _out({'campaign': a.name, 'config': r['config'],
                     'verified': [c['key'] for c in r['verified']],
                     'unverified': [c['key'] for c in r['unverified']],
                     'missing_keys': r['missing_keys'],
                     'note': 'emit sends verified tools only unless --allow-unverified'})
    data = campaigns_mod.load(cfg)
    return _out({'file': str(campaigns_mod._path(cfg)),
                 'campaigns': {k: {'description': v.get('description', ''),
                                   'destination': v.get('destination'),
                                   'members': len(v.get('members') or []),
                                   'subjects': v.get('subjects') or [],
                                   'require_verified': v.get('require_verified', True)}
                               for k, v in data.items()}})


def cmd_subjects(cfg, a):
    if a.new:
        return _out(subjects_mod.add_subject(
            cfg, a.new, label=a.label,
            terms=[x.strip() for x in (a.terms or '').split(',') if x.strip()],
            origins=[x.strip() for x in (a.origins or '').split(',') if x.strip()]))
    if a.classify:
        return _out(subjects_mod.assign(cfg, keys=a.keys or None,
                                        dry_run=a.dry_run, force=a.force))
    subs = subjects_mod.load(cfg)
    sh = subjects_mod.shelves(cfg)
    return _out({
        'file': str(subjects_mod._path(cfg)),
        'subjects': {k: {'label': v.get('label', k),
                         'terms': len(v.get('terms') or []),
                         'origins': len(v.get('origins') or []),
                         'cards': len(sh.get(k, {}).get('cards') or [])}
                     for k, v in subs.items()},
        'unsorted': len(sh.get(subjects_mod.UNSORTED, {}).get('cards') or []),
        'note': 'subjects organise the library; retrieval stays free-text',
    })


def cmd_subject(cfg, a):
    return _out(subjects_mod.set_subject(cfg, a.key, a.subject))


def cmd_tokens(cfg, a):
    """Show the vault wiring. Note NAMES and resolution STATUS only - never a value."""
    out = {'tokens_dir': str(tokens_mod.tokens_dir(cfg)),
           'notes': tokens_mod.list_notes(cfg)}
    if a.check:
        checks = []
        for c in store.read_cards(cfg):
            want = tokens_mod.requirements(c, a.machine)
            if not want:
                continue
            for ptr in want:
                r = tokens_mod.resolve(cfg, ptr)
                checks.append({'key': c['key'], 'env': r.get('env'),
                               'note': r.get('note'), 'resolves': bool(r.get('found')),
                               'why': r.get('why'),
                               'candidates': r.get('candidates')})
        out['checks'] = checks
        out['note'] = 'resolves=true means a value was parsed; the value is not shown'
    return _out(out)


def cmd_servers(cfg, a):
    if a.up:
        # Bring one online and report a DEFINITE state. A cold start submits a
        # PBS allocation, so --wait is how long to watch before answering
        # 'starting' -- which is a real answer, not a failure.
        return _out(servers_mod.bring_up(cfg, a.up, wait=float(a.wait or 0),
                                         execute=not a.dry_run))
    if a.stop:
        return _out(servers_mod.stop(cfg, a.stop))
    if a.probe:
        rows = {d['name']: d for d in servers_mod.defined()}
        d = rows.get(a.probe)
        if not d:
            raise SystemExit(f'no server named {a.probe!r}; known: '
                             + ', '.join(sorted(rows)))
        host = d.get('host') or '127.0.0.1'
        host = '127.0.0.1' if host in {'0.0.0.0', '::'} else host
        return _out(servers_mod.probe(f"http://{host}:{d.get('port')}/mcp"))
    if a.validate:
        out = {}
        for d in servers_mod.defined():
            out[d['name']] = servers_mod.validate(d['config'])
        return _out({'validated': out})
    return _out(servers_mod.survey(cfg, scan_ports=a.scan_ports))


def cmd_servers_new(cfg, a):
    res = servers_mod.define_server(
        a.name, template=a.template, queue=a.queue, nodes=a.nodes,
        walltime=a.walltime, account=a.account, base_dir=a.base_dir, port=a.port)
    if res.get('created') and not a.no_validate:
        res['validation'] = servers_mod.validate(res['created'])
        if not res['validation'].get('valid'):
            res['warning'] = ('loam rejected this config; fix it before launching. '
                              'It was left on disk so you can edit it.')
    return _out(res)


def cmd_batch_probe(cfg, a):
    res = hpcverify.batch_probe(
        cfg, a.key, machine=a.machine, rows=a.rows,
        queue=(None if a.any_queue else a.queue), timeout_each=a.timeout_each,
        poll_seconds=a.poll, max_wait=a.max_wait, stamp=not a.no_stamp)
    return _out(res)


def cmd_stats(cfg, a):
    s = store.stats(cfg)
    s['index'] = index.available()
    s['usage_entries'] = len(usagelog.read(cfg, limit=10**6))
    return _out(s)


def cmd_usage(cfg, a):
    return _out({'entries': usagelog.read(cfg, limit=a.limit)})


def cmd_index(cfg, a):
    if a.action == 'build':
        return _out(index.build(cfg, store.read_cards(cfg)))
    return _out({'available': index.available(), 'usable': index.usable()})


def cmd_web(cfg, a):
    from . import server
    server.serve(cfg, port=a.port, open_browser=not a.no_open)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='repoagent',
                                description='Corpus of verified software-artifact cards.')
    p.add_argument('--config', help='path to config.json')
    sub = p.add_subparsers(dest='cmd', required=True)

    s = sub.add_parser('config', help='show resolved config')
    s.add_argument('--env', action='store_true', help='emit shell exports')
    s.set_defaults(fn=cmd_config)

    s = sub.add_parser('sources', help='list registered sources')
    s.set_defaults(fn=cmd_sources)

    s = sub.add_parser('seed', help='seed the corpus from a source')
    s.add_argument('--source', default='all')
    s.add_argument('--resolve-forks', action='store_true',
                   help='ask GitHub whether each own-owner clone is a fork (slow)')
    s.add_argument('--limit', type=int)
    s.set_defaults(fn=cmd_seed)

    s = sub.add_parser('pin', help='attach upstream truth (HEAD, archived, rename)')
    s.add_argument('target', nargs='?')
    s.add_argument('--limit', type=int)
    s.set_defaults(fn=cmd_pin)

    s = sub.add_parser('verify', help='check capability claims against pinned source')
    s.add_argument('target')
    s.add_argument('--terms', required=True, help='comma-separated')
    s.set_defaults(fn=cmd_verify)

    s = sub.add_parser('docs', help='ingest README + docs tree')
    s.add_argument('target', nargs='?')
    s.add_argument('--prefer', choices=('local', 'upstream'), default='local')
    s.add_argument('--local-only', action='store_true',
                   help='only cards with a checkout on disk (no gh calls)')
    s.add_argument('--limit', type=int)
    s.set_defaults(fn=cmd_docs)

    s = sub.add_parser('find', help='task -> card (corpus-first, live fallback)')
    s.add_argument('task')
    s.add_argument('--limit', type=int, default=5)
    s.add_argument('--agent', default='unknown')
    s.add_argument('--no-live', action='store_true')
    s.set_defaults(fn=cmd_find)

    s = sub.add_parser('serve', help='hand one card to an agent (and log it)')
    s.add_argument('key')
    s.add_argument('--agent', default='unknown')
    s.add_argument('--task', default='')
    s.add_argument('--raw', action='store_true', help='print SKILL.md text only')
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser('emit', help='write SKILL.md files')
    s.add_argument('target', nargs='?')
    s.add_argument('--out', type=Path)
    s.add_argument('--all', action='store_true',
                   help='emit EVERY card, including uncurated stubs (rarely wanted)')
    s.add_argument('--only-pinned', action='store_true')
    s.add_argument('--limit', type=int)
    s.set_defaults(fn=cmd_emit)

    s = sub.add_parser('drift', help='nightly HEAD-vs-pin sweep (deterministic)')
    s.add_argument('--limit', type=int)
    s.add_argument('--all', action='store_true', help='recheck even fresh cards')
    s.add_argument('--only-pinned', action='store_true')
    s.set_defaults(fn=cmd_drift)

    s = sub.add_parser('board', help='drift board')
    s.add_argument('--counts', action='store_true')
    s.set_defaults(fn=cmd_board)

    s = sub.add_parser('pref', help='pin a repo for a task (hard, with reported escape)')
    s.add_argument('target')
    s.add_argument('pattern')
    s.add_argument('--clear', action='store_true')
    s.set_defaults(fn=cmd_pref)

    s = sub.add_parser('platform', help='record a per-machine recipe')
    s.add_argument('target')
    s.add_argument('name')
    s.add_argument('--fork')
    s.add_argument('--module', action='append')
    s.add_argument('--env', action='append', metavar='K=V')
    s.add_argument('--install', action='append', help='portable form')
    s.add_argument('--install-literal', action='append', help='as actually proven')
    s.add_argument('--verified', action='store_true',
                   help='ONLY pass this from a job that really ran on that machine')
    s.add_argument('--notes')
    s.add_argument('--source')
    s.set_defaults(fn=cmd_platform)

    s = sub.add_parser('verify-platform',
                       help='smoke-test recipes through loam\'s hpc MCP server')
    s.add_argument('keys', nargs='*')
    s.add_argument('--machine', default='aurora')
    s.add_argument('--queue', default='debug',
                   help='the queue the server MUST report; no MCP tool accepts a '
                        'queue, so this is a guard, not a request')
    s.add_argument('--any-queue', action='store_true',
                   help='stamp regardless of which queue the server reports')
    s.add_argument('--tier', type=int, default=1, choices=(1, 2))
    s.add_argument('--all-pending', action='store_true')
    s.add_argument('--module', help='comma-separated import names to probe')
    s.add_argument('--limit', type=int)
    s.add_argument('--dry-run', action='store_true',
                   help='show what would be staged and registered; touches nothing')
    s.set_defaults(fn=cmd_verify_platform)

    s = sub.add_parser('install-platform',
                       help="run a card's install recipe on a worker (NOT verification)")
    s.add_argument('keys', nargs='*')
    s.add_argument('--machine', default='aurora')
    s.add_argument('--queue', default='debug')
    s.add_argument('--any-queue', action='store_true')
    s.add_argument('--timeout', type=int, default=3600)
    s.add_argument('--limit', type=int, default=10)
    s.add_argument('--dry-run', action='store_true')
    s.add_argument('--with-secrets', action='store_true',
                   help='read declared secret pointers from the Obsidian vault and '
                        'place them in a 0600 file on the machine (one transport)')
    s.set_defaults(fn=cmd_install_platform)

    s = sub.add_parser('api',
                       help="read a package's functions/CLI from source at its sha")
    s.add_argument('keys', nargs='*')
    s.add_argument('--limit', type=int, default=10,
                   help='max cards per run (each hits the GitHub API)')
    s.add_argument('--max-files', type=int, default=8,
                   help='source files to read per card')
    s.add_argument('--show', action='store_true', help='print what is stored')
    s.add_argument('--force', action='store_true',
                   help='re-extract cards that already have an API surface')
    s.set_defaults(fn=cmd_api)

    s = sub.add_parser('campaign',
                       help='campaign-scoped skills: pick tools, export them to one place')
    s.add_argument('name', nargs='?', help='campaign to show or emit')
    s.add_argument('--emit', action='store_true', help='write the skills + manifest')
    s.add_argument('--dry-run', action='store_true')
    s.add_argument('--allow-unverified', action='store_true',
                   help='also send tools no run has proven (the skill says so)')
    s.add_argument('--new', metavar='NAME', help='define a campaign')
    s.add_argument('--destination', help='where its skills are written')
    s.add_argument('--description')
    s.add_argument('--members', help='comma-separated card keys')
    s.add_argument('--subjects', help='comma-separated shelves to include wholesale')
    s.set_defaults(fn=cmd_campaign)

    s = sub.add_parser(
        'focus', help='the skills you want ported or validated, in your order')
    s.add_argument('name', nargs='?', help='focus list to show or act on')
    s.add_argument('--new', help='create a focus list with this name')
    s.add_argument('--add', help='comma-separated card keys to put on the list')
    s.add_argument('--key', help='one card key, for --state')
    s.add_argument('--state', choices=list(focus_mod.ITEM_STATES),
                   help='what HAPPENED to the item; not a claim about the tool')
    s.add_argument('--evidence', default='',
                   help='required for ported/validated/blocked: job id, log path, '
                        'card key, or the measured failure')
    s.add_argument('--mine', action='store_true',
                   help="you own this list (required to set todo or dropped)")
    s.add_argument('--next', action='store_true',
                   help='show what to work on now, in your order')
    s.add_argument('--limit', default='5')
    s.add_argument('--note', default='')
    s.add_argument('--by', default='')
    s.add_argument('--machine', default='aurora')
    s.add_argument('--survey', action='store_true',
                   help='is each item installed on the machine? reads the corpus')
    s.add_argument('--live', action='store_true',
                   help='with --survey, also ask the machine itself')
    s.add_argument('--plan-install', action='store_true', dest='plan_install',
                   help='show the recorded steps an install WOULD run; runs nothing')
    s.add_argument('--install', action='store_true',
                   help='install the items that need it (dry run without --execute)')
    s.add_argument('--execute', action='store_true',
                   help='actually run the install steps')
    s.add_argument('--queue', default=None)
    s.set_defaults(fn=cmd_focus)

    s = sub.add_parser('subjects', help='library shelves; classify cards into them')
    s.add_argument('keys', nargs='*', help='limit --classify to these cards')
    s.add_argument('--classify', action='store_true')
    s.add_argument('--dry-run', action='store_true')
    s.add_argument('--force', action='store_true',
                   help='also overwrite subjects a human set (normally sticky)')
    s.add_argument('--new', metavar='KEY', help='define a new subject')
    s.add_argument('--label')
    s.add_argument('--terms', help='comma-separated')
    s.add_argument('--origins', help='comma-separated owner/name')
    s.set_defaults(fn=cmd_subjects)

    s = sub.add_parser('subject', help="set one card's subject (sticky)")
    s.add_argument('key')
    s.add_argument('subject')
    s.set_defaults(fn=cmd_subject)

    s = sub.add_parser('tokens',
                       help='Obsidian token notes and whether card pointers resolve')
    s.add_argument('--check', action='store_true',
                   help='resolve every declared pointer (status only, never values)')
    s.add_argument('--machine', default='aurora')
    s.set_defaults(fn=cmd_tokens)

    s = sub.add_parser('servers',
                       help='which HPC MCP servers are defined, which are up, '
                            'and with what allocation')
    s.add_argument('--scan-ports', action='store_true',
                   help='also probe 8040-8099 for servers with no config here')
    s.add_argument('--validate', action='store_true',
                   help="run every config through loam's own loader instead")
    s.add_argument('--up', metavar='NAME',
                   help='bring this server online (idempotent: never starts a '
                        'second one)')
    s.add_argument('--stop', metavar='NAME',
                   help='stop a server this app started (SIGINT, never -9: the '
                        'allocation is released in the SIGINT handler)')
    s.add_argument('--probe', metavar='NAME', help='ask one server if it is up')
    s.add_argument('--wait', default='0',
                   help='with --up, seconds to watch for it to answer before '
                        "reporting 'starting'")
    s.add_argument('--dry-run', action='store_true',
                   help='with --up, show the launch command and start nothing')
    s.set_defaults(fn=cmd_servers)

    s = sub.add_parser('servers-new',
                       help='define a new HPC MCP server with its own allocation')
    s.add_argument('name')
    s.add_argument('--template', help='config to derive from (default verify-server.yaml)')
    s.add_argument('--queue')
    s.add_argument('--nodes', type=int)
    s.add_argument('--walltime', help='HH:MM:SS')
    s.add_argument('--account')
    s.add_argument('--base-dir')
    s.add_argument('--port', type=int, help='default: next free in 8040-8099')
    s.add_argument('--no-validate', action='store_true')
    s.set_defaults(fn=cmd_servers_new)

    s = sub.add_parser('batch-probe',
                       help='tier 3: a small REAL run_batch onto tiles for one card')
    s.add_argument('key')
    s.add_argument('--machine', default='aurora')
    s.add_argument('--rows', type=int, default=5)
    s.add_argument('--queue', default='debug')
    s.add_argument('--any-queue', action='store_true')
    s.add_argument('--timeout-each', type=float, default=300.0)
    s.add_argument('--poll', type=float, default=20.0)
    s.add_argument('--max-wait', type=float, default=900.0)
    s.add_argument('--no-stamp', action='store_true')
    s.set_defaults(fn=cmd_batch_probe)

    s = sub.add_parser('stats', help='corpus stats')
    s.set_defaults(fn=cmd_stats)

    s = sub.add_parser('usage', help='serve log')
    s.add_argument('--limit', type=int, default=50)
    s.set_defaults(fn=cmd_usage)

    s = sub.add_parser('index', help='optional vector index')
    s.add_argument('action', nargs='?', default='status', choices=('status', 'build'))
    s.set_defaults(fn=cmd_index)

    s = sub.add_parser('web', help='browse shelves on localhost')
    s.add_argument('--port', type=int)
    s.add_argument('--no-open', action='store_true')
    s.set_defaults(fn=cmd_web)
    return p


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    cfg = config.load(Path(a.config) if a.config else None)
    store.ensure_dirs(cfg)
    return a.fn(cfg, a)


if __name__ == '__main__':
    raise SystemExit(main())
