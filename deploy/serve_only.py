"""Start loam's managed HPC MCP server and nothing else.

`python -m loam <config>` runs `Campaign(cfg).run(cfg.rounds)` - the whole
campaign, agents and all. RepoAgent wants only the server: it drives
register_tool / run_code / run_batch itself over the MCP wire. So this reuses
loam's own `managed_hpc_server` lifecycle and then simply waits.

  cd /Users/architvasan/Desktop/Code/loam_developing/loam
  HPC_MIN_BATCH_ROWS=1 .venv/bin/python \
      /Users/architvasan/Desktop/Code/ClaudeSuggestions/repo_agent/deploy/serve_only.py \
      /Users/architvasan/Desktop/Code/ClaudeSuggestions/repo_agent/deploy/verify-server.yaml

Stop with Ctrl-C (SIGINT). Never kill -9: the allocation leaks.
"""

import argparse
import asyncio
import logging
import os
import sys

from loam.config import load
from loam.launcher import managed_hpc_server


async def main(config_path: str) -> None:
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
args = parser.parse_args()
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s')
try:
    asyncio.run(main(args.config))
except KeyboardInterrupt:
    print('\ninterrupted; allocation released.')
