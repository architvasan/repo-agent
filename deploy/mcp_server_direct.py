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

WHAT THIS CANNOT DO: run a loam campaign. An earlier version of this docstring
claimed run_batch "is registered in direct mode too". That was wrong, and a live
tools/list disproved it. mcp_server.py builds its tool list as

    # run_batch needs EL; the other tools are also useful in direct mode.
    tools = [run_code, write_files, inspect_filesystem, batch_status,
             register_tool, list_tools, list_batches, pool_status]
    if cluster:
        tools.append(run_batch)

so direct mode serves 8 tools and never run_batch -- correctly, because
hpc_agent.run_batch submits through self._client.submit_batch on the EL pool,
which direct mode has no client for. But loam's client-side gate,
execution.py MCP_FULL, requires run_batch UNCONDITIONALLY, so
check_mcp_tools() raises "missing required tools: run_batch" against any
direct-mode server. launcher.py retries that check every ~0.5s until
startup_timeout, treating a PERMANENT condition as a transient one: with
startup_timeout 36000 it spun for 90 minutes over 20,000+ POST /mcp 200 OK
and never reached Campaign.run(), which is why the campaign showed 0 rounds.

So this file is useful for probing a pool by hand (run_code on a pinned tile,
inspect_filesystem, register_tool), and it is NOT a campaign server. Point
`server_script` at loam's own scripts/mcp_server.py for a campaign: that entry
point sets cluster=True and reads HPC_NNODES, which loam already exports.

Row count becomes pool_size rather than nodes*tiles, which is correct for probe
rows.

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
def _default_scripts_dir() -> str:
    """Derive the dir from the installed loam package rather than hardcoding it.

    This used to be an absolute path under one developer's home directory,
    which both broke every other checkout and published that layout in a
    public repository.
    """
    import loam
    return str(pathlib.Path(loam.__file__).resolve().parent.parent
               / 'skills' / 'hpc-deployment' / 'scripts')


_LOAM_SCRIPTS = os.environ.get('LOAM_HPC_SCRIPTS') or _default_scripts_dir()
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
