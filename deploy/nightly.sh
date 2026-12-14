#!/bin/zsh
# RepoAgent nightly maintenance.
#
# Deliberately does NOT start an Aurora allocation. It re-pins, re-reads local
# docs, and verifies platform recipes ONLY if an MCP server happens to be
# reachable; with none up it no-ops at exit 0 and records the skip, which the
# board surfaces as verification going stale. A nightly that could bring up its
# own allocation would spend node-hours unattended, which is not a thing a cron
# entry should decide.
#
# Install:   launchctl load -w ~/Library/LaunchAgents/com.repoagent.nightly.plist
# Uninstall: launchctl unload -w ~/Library/LaunchAgents/com.repoagent.nightly.plist
#            rm ~/Library/LaunchAgents/com.repoagent.nightly.plist

set -u
REPO="/Users/architvasan/Desktop/Code/ClaudeSuggestions/repo_agent"
LOGDIR="${HOME}/Desktop/RepoLibrary/_state/logs"
mkdir -p "$LOGDIR"
LOG="${LOGDIR}/nightly-$(date +%Y-%m-%d).jsonl"

cd "$REPO" || exit 0

run() {   # run() <step> <args...>: record the step's JSON, never abort the run
  local step="$1"; shift
  local started out rc
  started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  out="$(python3 -m repoagent "$@" 2>&1)"; rc=$?
  python3 - "$step" "$started" "$rc" "$out" <<'PY' >> "$LOG"
import json, sys
step, started, rc, out = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
try:
    payload = json.loads(out)
except json.JSONDecodeError:
    payload = {'raw': out[-2000:]}
print(json.dumps({'step': step, 'at': started, 'rc': rc, 'result': payload},
                 sort_keys=True))
PY
}

run pins     drift --only-pinned --all
run docs     docs --local-only
run verify   verify-platform --all-pending --machine aurora --any-queue

# Keep a month of logs, no more.
find "$LOGDIR" -name 'nightly-*.jsonl' -mtime +30 -delete 2>/dev/null
exit 0
