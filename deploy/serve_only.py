"""Start loam's managed HPC MCP server and nothing else.

`python -m loam <config>` runs `Campaign(cfg).run(cfg.rounds)` - the whole
campaign, agents and all. RepoAgent wants only the server: it drives
register_tool / run_code / run_batch itself over the MCP wire. So this reuses
loam's own `managed_hpc_server` lifecycle and then simply waits.

  cd /Users/architvasan/Desktop/Code/loam_developing/loam
  HPC_MIN_BATCH_ROWS=1 .venv312/bin/python \
      /Users/architvasan/Desktop/Code/ClaudeSuggestions/repo_agent/deploy/serve_only.py \
      /Users/architvasan/Desktop/Code/ClaudeSuggestions/repo_agent/deploy/verify-server.yaml

Stop with Ctrl-C (SIGINT). Never kill -9: the allocation leaks.
"""

import argparse
import asyncio
import json
import logging
import os
import pathlib
import sys

# warm_endpoint lives beside this file; Finder/cron may not put it on sys.path.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from loam.config import load
from loam.launcher import managed_hpc_server


async def main(config_path: str, warm_first: bool = False,
               warm_timeout: float = 14400.0) -> None:
    cfg = load(config_path)
    deployment = cfg.execution.hpc
    if cfg.execution.mode != 'hpc' or deployment is None:
        sys.exit('config is not execution.mode: hpc - nothing to serve')
    allocation = deployment.allocation
    print('--- loam HPC MCP server (serve only, no campaign) ---')
    print(f'  account : {allocation.account}')
    print(f'  queue   : {allocation.queue}')
    print(f'  nodes   : {allocation.nodes}   walltime: {allocation.walltime}')
    print(f'  base_dir: {deployment.base_dir}')
    print(f'  min rows: HPC_MIN_BATCH_ROWS='
          f'{os.environ.get("HPC_MIN_BATCH_ROWS", "(unset -> floor is 32)")}')
    if warm_first:
        # A cold uep's 422 kills loam's startup outright: the SDK's submit thread
        # raises, Academy re-raises, managed_hpc_server aborts. So absorb the cold
        # start out here first, where a retry loop is allowed to take its time.
        from warm_endpoint import warm
        print('\n--- warming the user endpoint first ---', flush=True)
        res = warm(config_path, timeout=warm_timeout)
        print(json.dumps(res, indent=1, default=str), flush=True)
        if not (res.get('warm') or res.get('skipped')):
            sys.exit('endpoint did not come up; not starting the server')
        print('--- uep warm; starting the server ---\n', flush=True)

    print('  waiting for the allocation; PBS queue wait is free.', flush=True)
    async with managed_hpc_server(cfg):
        print(f'\nSERVER UP: {cfg.execution.mcp_url}', flush=True)
        print('Point RepoAgent at it, e.g.\n'
              f'  python3 -m repoagent verify-platform --all-pending '
              f'--machine aurora --queue {allocation.queue}\n'
              'Ctrl-C here when done.', flush=True)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            print('\nshutting down; releasing the allocation.', flush=True)
            raise


parser = argparse.ArgumentParser(prog='serve_only')
parser.add_argument('config')
parser.add_argument('--warm', action='store_true',
                    help='warm the user endpoint before starting (recommended: a '
                         'cold-start 422 otherwise aborts loam startup)')
parser.add_argument('--warm-timeout', type=float, default=14400.0,
                    help='total seconds to wait for the uep (default 4h)')
args = parser.parse_args()
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s')
try:
    asyncio.run(main(args.config, warm_first=args.warm,
                 warm_timeout=args.warm_timeout))
except KeyboardInterrupt:
    print('\ninterrupted; allocation released.')
