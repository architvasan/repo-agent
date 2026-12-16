"""THE single write chokepoint.

Every entry path - three seeders, live fallback auto-ingest, docs refresh, drift
sweep, platform capture - writes through `upsert()`. That invariant is what makes
dedup, the seen-index and (later) integrity hooks happen exactly once. PaperAgent
got this right and it is the one thing to preserve verbatim; it got LOCKING wrong
(no fcntl anywhere, state.json rewritten whole), which is fine for one daily cron
and not fine for parallel Aurora fan-out. So: flock on every mutation.
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import cards as _cards


def kind_dir(cfg, kind: str) -> Path:
    return cfg.corpus_dir / kind


def metadata_path(cfg, kind: str) -> Path:
    return kind_dir(cfg, kind) / 'metadata.jsonl'


def state_path(cfg) -> Path:
    return cfg.corpus_dir / '_state' / 'state.json'


def lock_path(cfg) -> Path:
    return cfg.corpus_dir / '_state' / '.corpus.lock'


def ensure_dirs(cfg) -> None:
    (cfg.corpus_dir / '_state').mkdir(parents=True, exist_ok=True)


@contextmanager
def corpus_lock(cfg):
    """Exclusive across processes. Held for the whole read-modify-write."""
    ensure_dirs(cfg)
    lp = lock_path(cfg)
    with open(lp, 'a+') as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_state(cfg) -> dict:
    p = state_path(cfg)
    if not p.exists():
        return {'seen': {}, 'settings': {}, 'drift': {}, 'runs': []}
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError:
        return {'seen': {}, 'settings': {}, 'drift': {}, 'runs': []}


def save_state(cfg, state: dict) -> None:
    _atomic_write(state_path(cfg), json.dumps(state, indent=1, sort_keys=True))


def read_cards(cfg, kind: str | None = None) -> list[dict]:
    out = []
    kinds = [kind] if kind else list(_cards.KINDS)
    for k in kinds:
        p = metadata_path(cfg, k)
        if not p.exists():
            continue
        for line in p.read_text(errors='replace').splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def by_key(cfg, kind: str | None = None) -> dict[str, dict]:
    return {c['key']: c for c in read_cards(cfg, kind) if c.get('key')}


def get(cfg, key: str) -> dict | None:
    return by_key(cfg).get(key)


def _rewrite_kind(cfg, kind: str, records: list[dict]) -> None:
    body = ''.join(json.dumps(r, sort_keys=True) + '\n' for r in records)
    _atomic_write(metadata_path(cfg, kind), body)


_BOOL_OWNED_BY_UPDATES = ('drifted', 'archived')


# A deliberate erase. `_merge` drops empty values so a seeder that knows only an
# origin cannot blank a pinned sha -- but that also made a human edit unable to
# DELETE anything: clearing a note in the dashboard silently kept the old text.
# An explicit sentinel separates "I have nothing to say about this field" (empty,
# ignored) from "remove what is there" (this value, honoured).
CLEAR = '__repoagent_clear__'


def _merge(old: dict, new: dict) -> dict:
    """Field-wise merge that never silently drops a verified fact.

    A seeder that knows only an origin must not blank a pinned sha written by
    `verify`, and a docs refresh must not blank a platform recipe. So: new values
    win only when they are non-empty, and the nested blocks merge key-wise.
    """
    out = dict(old)
    is_full_card = 'added_at' in new      # built by cards.new_card, not a patch
    for k, v in new.items():
        if k in ('added_at', 'source'):
            continue  # provenance is first-write-wins
        if v == CLEAR:
            out[k] = None
            continue
        if k == 'reviews':
            # APPEND, never replace. Every other field here is last-write-wins,
            # which for reviews would mean the second person to file one silently
            # deletes the first -- and the one most likely to be overwritten is
            # the oldest, which is usually the one that found the problem.
            # Dedupe on (author, at) so a repeated write is idempotent but two
            # genuine reviews from the same person at different times both stand.
            seen = {(r.get('author'), r.get('at')) for r in (old.get(k) or [])}
            out[k] = list(old.get(k) or []) + [
                r for r in (v or []) if (r.get('author'), r.get('at')) not in seen]
            continue
        if k in ('local', 'docs'):
            merged = dict(old.get(k) or {})
            for kk, vv in (v or {}).items():
                if vv == CLEAR:
                    # CLEAR was honored only at the TOP level, so a false claim
                    # stored INSIDE one of these blocks could not be retracted at
                    # all: an empty value reads as "no change" and the wrong value
                    # survived every attempt to remove it.
                    merged.pop(kk, None)
                elif vv not in (None, '', [], {}):
                    merged[kk] = vv
            out[k] = merged
        elif k == 'platforms':
            merged = dict(old.get(k) or {})
            for pname, pentry in (v or {}).items():
                base = dict(merged.get(pname) or _cards.platform_entry())
                for kk, vv in (pentry or {}).items():
                    if vv == CLEAR:
                        # Retracting a per-machine claim is the whole reason this
                        # path exists: `reduce` asserted four import names for a
                        # C++ program with no Python module, and nothing could
                        # take them back.
                        #
                        # Take the empty form from the SCHEMA, not from the value
                        # being cleared. Typing off the current value cannot
                        # restore a list that is presently None -- clearing
                        # import_modules on a card that had never set it left None,
                        # which reads as "nobody assessed this" when the point was
                        # to record "assessed: there is no Python module".
                        #
                        # The same path is what lets a per-platform verdict be
                        # retracted at all: `blocked` on openmm/openmm said "not an
                        # installable Python package", which stopped being true the
                        # moment a cmake+wrapper recipe built OpenMM 8.2.0 with a
                        # working OpenCL platform -- and neither pop() nor writing
                        # '' could remove it, because both look like "no new
                        # value". Retraction must be EXPLICIT (this sentinel),
                        # never a side effect of an empty field.
                        blank = _cards.platform_entry().get(kk, None)
                        base[kk] = ([] if isinstance(blank, list)
                                    else {} if isinstance(blank, dict)
                                    else '' if isinstance(blank, str) else None)
                    elif vv not in (None, '', [], {}):
                        base[kk] = vv
                merged[pname] = base
            out[k] = merged
        elif k == 'preference':
            merged = dict(old.get(k) or {})
            merged.update(v or {})
            out[k] = merged
        elif isinstance(v, bool):
            # Booleans need an owner. A freshly built card carries `drifted:
            # False` as a SCHEMA DEFAULT, not as a finding, and letting it win
            # silently cleared the 4 real drift flags the sweep had set. A full
            # card is identifiable by `added_at`; only a partial update (what
            # drift.sweep and pin_card emit) may assert a boolean.
            if not is_full_card:
                out[k] = v
        elif v not in (None, '', [], {}):
            out[k] = v
    out['key'] = _cards.norm_key(out)
    return out


def upsert(cfg, new_cards: list[dict], source: str | None = None) -> dict:
    """The chokepoint. Returns {added, updated, keys}.

    Dedup is by `norm_key`, enforced here and nowhere else.
    """
    if not new_cards:
        return {'added': 0, 'updated': 0, 'keys': []}
    with corpus_lock(cfg):
        state = load_state(cfg)
        seen = state.setdefault('seen', {})
        added = updated = 0
        touched_kinds: dict[str, dict[str, dict]] = {}

        for c in new_cards:
            c = dict(c)
            if source and not c.get('source'):
                c['source'] = source
            c['key'] = _cards.norm_key(c)
            kind = c['kind']
            if kind not in touched_kinds:
                touched_kinds[kind] = {x['key']: x for x in read_cards(cfg, kind)
                                       if x.get('key')}
            existing = touched_kinds[kind].get(c['key'])
            if existing:
                touched_kinds[kind][c['key']] = _merge(existing, c)
                updated += 1
            else:
                c.setdefault('added_at', _cards.now())
                touched_kinds[kind][c['key']] = c
                seen[c['key']] = {'kind': kind, 'added_at': c['added_at'],
                                  'source': c.get('source')}
                added += 1

        for kind, recs in touched_kinds.items():
            _rewrite_kind(cfg, kind, sorted(recs.values(), key=lambda r: r['key']))
        save_state(cfg, state)
        return {'added': added, 'updated': updated,
                'keys': [c['key'] for c in new_cards]}


def stats(cfg) -> dict:
    all_cards = read_cards(cfg)
    per_kind: dict[str, int] = {}
    for c in all_cards:
        per_kind[c.get('kind', '?')] = per_kind.get(c.get('kind', '?'), 0) + 1
    return {
        'total': len(all_cards),
        'by_kind': per_kind,
        'pinned': sum(1 for c in all_cards if c.get('pinned_sha')),
        'drifted': sum(1 for c in all_cards if c.get('drifted')),
        'with_local': sum(1 for c in all_cards
                          if (c.get('local') or {}).get('canonical_path')),
        'platform_verified': sum(
            1 for c in all_cards
            if any(p.get('verified_on') for p in (c.get('platforms') or {}).values())),
        'corpus_dir': str(cfg.corpus_dir),
    }
