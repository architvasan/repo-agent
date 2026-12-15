"""CLI over repoagent.pack: assemble a downloadable skill pack for one domain.

The logic lives in repoagent/pack.py so this CLI and the app's /api/pack
endpoint build identical packs. See that module for what the tiers mean.
"""
import argparse, json, pathlib, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from repoagent import config, pack


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--keys-file', required=True,
                    help='JSON list of card keys to include')
    ap.add_argument('--out', required=True, help='directory to write')
    ap.add_argument('--name', default='skills', help='pack name, used in the index and archive')
    ap.add_argument('--machine', default='aurora')
    ap.add_argument('--no-tarball', action='store_true',
                    help='write the directory only; skip the archive')
    a = ap.parse_args()

    keys = json.loads(pathlib.Path(a.keys_file).read_text())
    if not isinstance(keys, list):
        ap.error('--keys-file must hold a JSON list of card keys')
    r = pack.build(config.load(), keys, a.out, name=a.name, machine=a.machine,
                   tarball=not a.no_tarball)
    print(json.dumps(r, indent=1))
    # A key the corpus does not hold is a real problem for whoever asked for it.
    return 1 if r['missing'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
