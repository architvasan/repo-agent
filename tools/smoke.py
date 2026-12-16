#!/usr/bin/env python3
"""Render every card and assert the invariants a skill must satisfy.

Written after a bug that nothing caught: 41 skills referenced
${REPOAGENT_SOFTWARE_ROOT} and none defined it, so every copied command block
died on `unbound variable`. Every check in the project passed, because none of
them read a card's own commands back. This is the cheapest check that would have
failed.

    python3 tools/smoke.py          # exit 1 if any invariant is violated

Deliberately NOT a unit test of internals: it renders the real corpus, because
the bug was in what a reader actually receives, not in any single function.
"""
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from repoagent import config, emit, store      # noqa: E402

# A credential, not a signature. `api_key=None` and `openai_api_key=''` are API
# surface read from upstream source; a real key has a value with entropy.
# The shell defines these; exporting them would be noise, and demanding it would
# make the check cry wolf on 100+ cards whose recipes correctly say ${HOME}.
SHELL_PROVIDES = {'HOME', 'USER', 'PWD', 'OLDPWD', 'PATH', 'SHELL', 'TMPDIR',
                  'HOSTNAME', 'LANG', 'TERM', 'LOGNAME', 'UID', 'EUID',
                  'LD_LIBRARY_PATH', 'PYTHONPATH', 'CUDA_VISIBLE_DEVICES'}

SECRET = re.compile(
    r'(ssh-rsa\s+AAAA|-----BEGIN (RSA|OPENSSH|EC) PRIVATE KEY|'
    r'\bAKIA[0-9A-Z]{16}\b|\bghp_[A-Za-z0-9]{20,}|'
    r'\b(api[_-]?key|token|secret|password)\s*[=:]\s*["\']'
    r'(?!None|none|change-me|xxx|your|<|\s*["\'])[^"\']{12,}["\'])')


def main() -> int:
    cfg = config.load()
    corpus = store.read_cards(cfg)
    fails: list[str] = []
    for c in corpus:
        key = c.get('key')
        try:
            md = emit.body(c, cfg, corpus)
        except Exception as e:                                  # noqa: BLE001
            fails.append(f'{key}: render raised {type(e).__name__}: {e}')
            continue

        # 1. Every variable a command spells must be defined in the same document
        #    -- except the ones the shell itself always provides.
        for var in re.findall(r'\$\{([A-Z_]+)\}', md):
            if var in SHELL_PROVIDES:
                continue
            if f'export {var}=' not in md and 'withheld from this card' not in md:
                fails.append(f'{key}: uses ${{{var}}} but never defines it -- a '
                             f'copied block dies on `unbound variable`')
                break
        # 2. No sentinel may survive to the reader.
        if '@@ROOTVAL' in md:
            fails.append(f'{key}: unresolved @@ROOTVAL sentinel in rendered output')
        # 3. A card stores pointers to secrets, never values.
        m = SECRET.search(md)
        if m:
            fails.append(f'{key}: looks like a live credential: {m.group(0)[:40]}')
        # 4. A tool nobody should use must say so FIRST, not in a footnote.
        plats = (c.get('platforms') or {}).values()
        if any((p or {}).get('trust') == 'do_not_use' for p in plats) or \
           any(r.get('verdict') == 'do_not_use' for r in (c.get('reviews') or [])):
            head = '\n'.join(md.splitlines()[:6])
            if 'DO NOT USE' not in head and 'DOES NOT WORK USABLY' not in head:
                fails.append(f'{key}: marked do_not_use but the warning is not at the top')

    print(f'cards rendered: {len(corpus)}')
    if fails:
        print(f'FAILURES: {len(fails)}')
        for f in fails[:40]:
            print(f'  - {f}')
        return 1
    print('all invariants hold')
    return 0


if __name__ == '__main__':
    sys.exit(main())
