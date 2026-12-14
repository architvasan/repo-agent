"""Link a card to a secret WITHOUT putting the secret in the card.

A card is the wrong place for a credential: the corpus is diffed nightly,
rendered into SKILL.md files, handed to agents, and shown in a dashboard. So a
card stores a POINTER only --

    {"env": "CHROMA_API_KEY", "note": "Chroma API key"}

-- and the value is read from the Obsidian vault at the moment it is needed.
Nothing here ever writes a value back into the corpus, the usage log, or a
rendered skill, and `redact()` exists so a value cannot reach a log by accident.
"""

from __future__ import annotations

import pathlib
import re

DEFAULT_VAULT = '/Users/architvasan/Documents/Obsidian Vault'
DEFAULT_DIR = 'Tokens for login'

# Lines that are commentary or a superseded value, not the live secret.
SKIP = re.compile(r'^\s*(old\b|previous\b|expired\b|#|//|-\s*old)', re.I)
# `NAME: value` / `NAME = value`
LABELLED = re.compile(r'^\s*(?P<k>[A-Za-z][A-Za-z0-9 _.-]{1,40})\s*[:=]\s*(?P<v>\S.*)$')


def tokens_dir(cfg) -> pathlib.Path:
    vault = (cfg.get('obsidian_vault') if cfg else None) or DEFAULT_VAULT
    sub = (cfg.get('tokens_dir') if cfg else None) or DEFAULT_DIR
    return pathlib.Path(vault).expanduser() / sub


def list_notes(cfg) -> list[str]:
    """Note NAMES only - safe to print, unlike their contents."""
    d = tokens_dir(cfg)
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob('*.md'))


# A credential shorter than this is a mis-parse, not a secret. The Chroma note
# ends with a ``` fence, which an earlier version happily returned as a 3-char
# "value" and reported as found.
MIN_SECRET_LEN = 12
PLAUSIBLE = re.compile(r'^[A-Za-z0-9_.\-]{%d,}$' % MIN_SECRET_LEN)


def _candidates(text: str) -> list[str]:
    """Plausible credentials in a note, best last.

    Token notes routinely pair the value with a usage snippet in a fenced code
    block, so the fence and the code inside it have to come out before anything
    is treated as a value - while still allowing a note whose ONLY copy of the
    token sits quoted inside that snippet.
    """
    lines, fenced, in_fence = [], [], False
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith('```'):
            in_fence = not in_fence
            continue
        (fenced if in_fence else lines).append(s)

    out = []
    for s in lines:
        if not s or SKIP.match(s):
            continue
        m = LABELLED.match(s)
        if m:
            v = m.group('v').strip().strip('"\'')
            if PLAUSIBLE.match(v):
                out.append(v)
        elif PLAUSIBLE.match(s):
            out.append(s)
    if not out:
        # Fallback: the token only appears quoted inside the snippet.
        for s in fenced:
            for q in re.findall(r'["\']([A-Za-z0-9_.\-]{%d,})["\']' % MIN_SECRET_LEN, s):
                out.append(q)
    return out


def _parse(text: str, prefer: str | None = None) -> str | None:
    """The live value. A rotated note appends, so the LAST candidate wins."""
    if prefer:
        want = prefer.strip().lower()
        for raw in text.splitlines():
            m = LABELLED.match(raw.strip())
            if m and m.group('k').strip().lower() in (want, want.replace('_', ' ')):
                v = m.group('v').strip().strip('"\'')
                if PLAUSIBLE.match(v):
                    return v
    c = _candidates(text)
    return c[-1] if c else None


def resolve(cfg, pointer: dict) -> dict:
    """Pointer -> {'env', 'note', 'found', 'value'}. `value` is never persisted."""
    note = pointer.get('note') or ''
    env = pointer.get('env') or ''
    d = tokens_dir(cfg)
    path = d / f'{note}.md'
    if not path.is_file():
        matches = [p for p in d.glob('*.md') if note.lower() in p.stem.lower()] \
            if d.is_dir() else []
        if len(matches) == 1:
            path = matches[0]
        else:
            return {'env': env, 'note': note, 'found': False,
                    'why': f'no note {note!r} under {d}',
                    'candidates': [p.stem for p in matches][:5]}
    value = _parse(path.read_text(errors='ignore'), pointer.get('field'))
    if not value:
        return {'env': env, 'note': path.stem, 'found': False,
                'why': 'note found but no plausible credential could be parsed '
                       f'from it (needs >= {MIN_SECRET_LEN} chars, no spaces)'}
    if len(value) < MIN_SECRET_LEN:
        return {'env': env, 'note': path.stem, 'found': False,
                'why': f'parsed a {len(value)}-char value, too short to be a '
                       'credential; refusing to report it as resolved'}
    return {'env': env, 'note': path.stem, 'found': True, 'value': value}


def redact(text: str, values) -> str:
    """Blank every known secret out of text bound for a log, card or skill."""
    for v in values:
        if v and len(str(v)) >= 8:
            text = text.replace(str(v), '<REDACTED>')
    return text


def requirements(card: dict, machine: str) -> list[dict]:
    """The secret pointers a card declares, card-level plus machine-level."""
    out = list(card.get('secrets') or [])
    entry = (card.get('platforms') or {}).get(machine) or {}
    out.extend(entry.get('secrets') or [])
    seen, uniq = set(), []
    for s in out:
        k = (s.get('env'), s.get('note'))
        if k not in seen:
            seen.add(k)
            uniq.append(s)
    return uniq
