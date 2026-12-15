"""Ask a model whether it can USE a RepoAgent skill, and grade the answers.

This tests the corpus's actual premise: that a weaker-than-frontier agent can
read an emitted SKILL.md and get the invocation right. It reads SKILL.md files
from a pack directory plus a JSON question set, and needs neither the corpus nor
a repoagent import, because THE PACK IS THE ARTIFACT UNDER TEST.

    python3 tools/skilleval.py --base-url http://HOST:PORT/v1 \
        --model a-model --pack ./biophysics-skills \
        --questions questions.json --out results.json

A model's reply is an ANSWER TO A QUESTION. Nothing here executes any of it.
"""
import argparse, json, re, sys, time, urllib.error, urllib.request

# An HPC compute node often exports http_proxy/https_proxy to reach the internet,
# and those variables also capture a request to a NODE-LOCAL address, handing it
# to a proxy that cannot route it. An empty ProxyHandler is the Python equivalent
# of `curl --noproxy '*'`, and is what lets this reach a model served on a node.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

SYSTEM = ('You are given one skill document describing a software package on an HPC '
          'machine. Answer ONLY from that document. If the document does not state '
          'something, reply exactly "not stated". Answer in at most 20 words, no preamble.')


def ask(base, model, skill, q, timeout=180, retries=2):
    body = json.dumps({
        # A REASONING model bills reasoning tokens against max_tokens and emits
        # content only afterwards. Measured against one: at max_tokens=160 it
        # spent 158 on reasoning, hit finish_reason=length and returned
        # content=None -- scored as three wrong answers while its reasoning field
        # plainly held the right ones. Give it room, and see the blank-handling
        # in ask() for why a blank must never be graded as wrong.
        'model': model, 'temperature': 0, 'max_tokens': 1024,
        'messages': [{'role': 'system', 'content': SYSTEM},
                     {'role': 'user',
                      'content': f'--- SKILL ---\n{skill}\n--- END SKILL ---\n\n{q}'}],
    }).encode()
    req = urllib.request.Request(base.rstrip('/') + '/chat/completions', data=body,
                                 headers={'Content-Type': 'application/json',
                                          'Authorization': 'Bearer dummy'})
    last = ''
    for attempt in range(retries + 1):
        try:
            with OPENER.open(req, timeout=timeout) as r:
                d = json.load(r)
            ch = d['choices'][0]
            txt = (ch['message'].get('content') or '').strip()
            if not txt:
                # A BLANK IS NOT A WRONG ANSWER. Distinguish the two, or the
                # harness silently converts its own truncation into a verdict
                # about the model.
                why = ch.get('finish_reason') or 'empty'
                rt = ((d.get('usage') or {}).get('completion_tokens_details') or {}
                      ).get('reasoning_tokens')
                return '', (f'no content (finish_reason={why}'
                            + (f', reasoning_tokens={rt}' if rt else '') + ')')
            return txt, ''
        except urllib.error.HTTPError as e:
            last = f'HTTP {e.code}: {e.read()[:200].decode(errors="replace")}'
        except Exception as e:                                   # noqa: BLE001
            last = f'{type(e).__name__}: {e}'
        if attempt < retries:
            time.sleep(4 * (attempt + 1))
    return '', last


def grade(ans: str, g: dict) -> bool:
    """A grader states what must appear and what must NOT.

    `reject` exists because the interesting failures are CONFIDENT WRONG ANSWERS
    -- a model that invents `rfd4_proteina` as the import name has not merely
    missed the answer, it has produced something that fails on line 1.
    """
    a = (ans or '').lower()
    if not a:
        return False
    for bad in g.get('reject', []):
        if bad.lower() in a:
            return False
    need = g.get('expect', [])
    if g.get('expect_any'):
        return any(x.lower() in a for x in g['expect_any'])
    return all(x.lower() in a for x in need)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base-url', required=True)
    ap.add_argument('--model', required=True)
    ap.add_argument('--pack', required=True)
    ap.add_argument('--questions', required=True)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()

    qs = json.loads(open(a.questions).read())
    rows, ok, n = [], 0, 0
    for q in qs:
        path = f"{a.pack.rstrip('/')}/{q['skill']}/SKILL.md"
        try:
            skill = open(path).read()
        except OSError as e:
            rows.append({**q, 'answer': '', 'pass': False, 'error': f'skill unreadable: {e}'})
            continue
        ans, err = ask(a.base_url, a.model, skill, q['q'])
        p = grade(ans, q)
        n += 1
        ok += p
        rows.append({'id': q['id'], 'skill': q['skill'], 'q': q['q'],
                     'answer': ans, 'pass': p, 'error': err})
        print(f"[{'PASS' if p else 'FAIL'}] {q['id']:22} {q['skill'][:26]:28} {(ans or err)[:88]}",
              flush=True)
    json.dump({'model': a.model, 'passed': ok, 'total': n, 'rows': rows},
              open(a.out, 'w'), indent=1)
    print(f'\n{a.model}: {ok}/{n} passed')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
