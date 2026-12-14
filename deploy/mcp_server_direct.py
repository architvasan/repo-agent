"""Start loam's HPC MCP server in DIRECT mode instead of cluster mode.

loam's mcp_server.py is importable with `create_server(cluster: bool = False)`,
but its __main__ block hardcodes cluster=True. Cluster mode builds a ClusterPool:
an ensemble-launcher cluster writes <base_dir>/ckpt_<hex>/<node>/<id>_comm.json
and every client agent blocks in ensemble_launcher's _wait_for_path until it
appears -- with checkpoint_timeout hardcoded to 300s in hpc_agent.py, not
configurable by env or config. On Aurora the EL cluster did not get there inside
300s: the ckpt directories WERE created (18:55, 19:50, 20:34 UTC, one per
attempt, each non-empty) but only as the clients were giving up, so every launch
failed with "0 of N client agents could be launched".

A verification server does not need an inference cluster. It needs run_code,
inspect_filesystem, run_batch and register_tool, and all four are registered in
direct mode too, where CampaignPool replaces ClusterPool and nothing waits on a
checkpoint. Row count becomes pool_size rather than nodes*tiles, which is correct
for probe rows.

This wraps loam rather than patching it, so loam stays upstream-clean.

  .venv312/bin/python deploy/serve_only.py --warm deploy/verify-server.yaml
      (with server_script pointed at this file)
"""

from __future__ import annotations

import os
import pathlib
import signal
import sys

# loam's scripts dir must be importable; worker_init also puts it on PYTHONPATH
# remotely, but this entry point runs locally.
_LOAM_SCRIPTS = os.environ.get(
    'LOAM_HPC_SCRIPTS',
    '/Users/architvasan/Desktop/Code/loam_developing/loam/skills/hpc-deployment/scripts',
)
if _LOAM_SCRIPTS not in sys.path:
    sys.path.insert(0, _LOAM_SCRIPTS)

from mcp_server import create_server  # noqa: E402

if __name__ == '__main__':
    # Same reason as loam's own entry point: make SIGTERM raise KeyboardInterrupt
    # so FastMCP's lifespan unwinds past its yield and Manager.close() runs,
    # instead of orphaning agents until walltime.
    signal.signal(signal.SIGTERM, signal.default_int_handler)

    transport = os.environ.get('HPC_MCP_TRANSPORT', 'stdio')
    options = {}
    if transport == 'http':
        options = {
            'host': os.environ.get('HPC_MCP_HOST', '127.0.0.1'),
            'port': int(os.environ.get('HPC_MCP_PORT', '8000')),
        }
    # cluster=False is the whole point. nnodes is a cluster-only argument.
    sys.stderr.write('mcp_server_direct: starting in DIRECT mode '
                     '(no EL cluster, no checkpoint wait)\n')
    sys.stderr.flush()
    create_server(cluster=False).run(transport=transport, **options)
