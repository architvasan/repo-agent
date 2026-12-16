#!/usr/bin/env python3
"""A card that spells a configured root must also define it.

Written after the bug this fixes: 33 cards named ${PROJECT_ROOT} and none
exported it, so every path built from it expanded to nothing. tools/smoke.py did
not catch it, because a card carrying a "Values withheld from this card" section
is exempted from its unbound-variable check -- correctly, since a withheld value
really has nothing to export. The hole was that a root the CONFIG KNOWS was
being treated as withheld too.

Cost of the bug: two agent campaigns each spent about twenty of their forty
steps searching the filesystem for model weights that were on disk the whole
time, because the one line naming where they live resolved to a bare path.

    python3 tests/test_emit_roots.py
"""
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from repoagent import emit      # noqa: E402

CFG = {'software_root': '/sw/root', 'software_root_var': 'REPOAGENT_SOFTWARE_ROOT',
       'project_root': '/proj/root', 'project_root_var': 'PROJECT_ROOT'}
SHELL = ('HOME', 'USER', 'PATH', 'PWD', 'TMPDIR', 'PYTHONPATH',
         'LD_LIBRARY_PATH', 'SHELL', 'HOSTNAME', 'CUDA_VISIBLE_DEVICES')


def card(**platform):
    base = {'source': 'upstream', 'blocked': ''}
    base.update(platform)
    return {'key': 'git:example.com/x/y', 'name': 'y', 'kind': 'tool',
            'platforms': {'aurora': base}}


def undefined(md):
    return sorted({v for v in re.findall(r'\$\{([A-Z_]+)\}', md)
                   if f'export {v}=' not in md and v not in SHELL})


def main():
    fails = []

    def check(name, cond, detail=''):
        print(f"  {'PASS' if cond else 'FAIL'}  {name}")
        if not cond:
            fails.append(f'{name}: {detail}')

    # 1. The weights env is where the live bug was: it names the staged weights.
    c = card(weights={'required': True,
                      'env': {'CHAI_DOWNLOADS_DIR': '/proj/root/models/chai'},
                      'why': 'ships no weights'})
    md = emit.body(c, CFG, [c])
    check('a weights env naming the project root exports it',
          'export PROJECT_ROOT=/proj/root' in md, undefined(md))
    check('no card is left naming an undefined configured root',
          'PROJECT_ROOT' not in undefined(md), undefined(md))

    # 2. The sentinel is an internal device and must never reach a reader.
    check('the @@ROOTVAL sentinel never reaches a reader', '@@ROOTVAL' not in md)

    # 3. A root the config does NOT define stays withheld -- that is the privacy
    #    guarantee, and this fix must not trade it away to resolve more paths.
    c2 = card(env={'X': '${LOAM_SOFTWARE_ROOT}/bin'})
    md2 = emit.body(c2, CFG, [c2])
    check('an unconfigured root is still withheld, not invented',
          'export LOAM_SOFTWARE_ROOT=' not in md2)
    check('and the reader is told it was withheld on purpose',
          'withheld from this card' in md2)

    # 4. With no config, no root is INVENTED. Note what this does NOT claim:
    #    rendering without a config does not redact the literal paths a card
    #    stores, because parameterize() has no rules to redact them by. That is
    #    pre-existing behaviour, not something the root-export change introduced;
    #    redaction is a property of the config you render with, so a card meant
    #    for sharing must be rendered with one. Asserting the stronger claim here
    #    would be asserting something the code has never done.
    md3 = emit.body(c, None, [c])
    check('no config invents no export',
          'export PROJECT_ROOT=' not in md3 and '@@ROOTVAL' not in md3)

    # 5. The install block kept its own export (the one path that always worked).
    c4 = card(install=['cd ${REPOAGENT_SOFTWARE_ROOT}/software && make'])
    md4 = emit.body(c4, CFG, [c4])
    check('the install block still exports the software root',
          'export REPOAGENT_SOFTWARE_ROOT=/sw/root' in md4, undefined(md4))

    print()
    if fails:
        print(f'{len(fails)} FAILED')
        for f in fails:
            print(f'  - {f}')
        return 1
    print('all root-export invariants hold')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
