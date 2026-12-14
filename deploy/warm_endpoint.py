"""Warm the Globus Compute user endpoint before loam starts.

Why this exists: the FIRST submit to a cold multi-user endpoint returns
422 ENDPOINT_NOT_ONLINE while the manager forks a user endpoint (uep) that needs
tens of seconds to register. loam is built to ride that out -- `_is_cold_endpoint`
retries for `cold_endpoint_timeout` -- but it never gets the chance: the SDK's
TaskSubmitter THREAD raises, Academy's manager re-raises it, and
`managed_hpc_server` aborts with "managed HPC MCP server exited with status 1
during startup". So the retry has to happen somewhere loam's startup path cannot
be killed by it, which is here.

CRITICAL: a Globus multi-user endpoint keys its uep on the user_endpoint_config.
A different config forks a DIFFERENT uep, so warming with anything other than the
exact config loam will send warms the wrong one and achieves nothing. This script
therefore reads the campaign YAML through loam's own loader rather than taking
allocation arguments of its own.

  .venv312/bin/python deploy/warm_endpoint.py deploy/verify-server.yaml
"""

from __future__ import annotations

import argparse
import json
import sys
import time


def probe() -> dict:
    """Runs ON the worker. Deliberately trivial: this proves the uep is
    registered and executing, nothing more."""
    import os
    import platform
    import socket
    return {
        'host': socket.gethostname(),
        'nodename': os.uname().nodename,
        'python': platform.python_version(),
        'pid': os.getpid(),
        'ZE_AFFINITY_MASK': os.environ.get('ZE_AFFINITY_MASK'),
    }


def warm(config_path: str, timeout: float = 1800.0, backoff: float = 15.0,
         task_timeout: float = 1500.0) -> dict:
    from globus_compute_sdk import Executor
    from loam.config import load

    cfg = load(config_path)
    deployment = cfg.execution.hpc
    if deployment is None or cfg.execution.mode != 'hpc':
        return {'error': 'config is not execution.mode: hpc'}
    if deployment.launch_mode != 'globus':
        return {'skipped': f'launch_mode is {deployment.launch_mode!r}; '
                           'no uep to warm'}

    env = deployment.environment()
    endpoint_id = env.get('HPC_GLOBUS_ENDPOINT_ID')
    endpoint_config = json.loads(env['HPC_ENDPOINT_CONFIG_JSON'])
    if not endpoint_id:
        return {'error': 'no endpoint_id in the config'}

    allocation = deployment.allocation
    print(f'warming uep on {endpoint_id}')
    print(f'  account {allocation.account} | queue {allocation.queue} | '
          f'nodes {allocation.nodes} | walltime {allocation.walltime}')
    print('  config keys sent: ' + ', '.join(sorted(endpoint_config)))
    print('  (this allocates nodes; the uep stays warm for loam to reuse)',
          flush=True)

    deadline = time.monotonic() + timeout
    wait, attempt, seen = backoff, 0, []
    while time.monotonic() < deadline:
        attempt += 1
        ex = None
        try:
            # NOT a `with` block. Executor.__exit__ calls shutdown(wait=True),
            # so when future.result() times out, the exit blocks forever waiting
            # on the very task that just timed out: the retry below is never
            # reached and nothing is logged. Shut it down explicitly instead.
            ex = Executor(endpoint_id=endpoint_id,
                          user_endpoint_config=endpoint_config)
            future = ex.submit(probe)
            result = future.result(timeout=task_timeout)
            return {'warm': True, 'attempts': attempt, 'worker': result,
                    'endpoint_id': endpoint_id,
                    'cold_errors': seen,
                    'next': 'start deploy/serve_only.py now, while it is warm'}
        except BaseException as exc:          # noqa: BLE001 - see below
            # Broad on purpose. A cold endpoint surfaces as ComputeAPIError(422),
            # but the SDK may also raise InvalidStateError from its own submit
            # thread when it sets an exception on an already-cancelled future.
            # Both mean "not ready yet"; neither should end the wait.
            text = f'{type(exc).__name__}: {exc}'
            fatal = not any(k in text for k in (
                'ENDPOINT_NOT_ONLINE', 'InvalidStateError', 'CANCELLED',
                'TimeoutError', 'not ready'))
            seen.append({'attempt': attempt, 'error': text[:300]})
            if fatal:
                return {'warm': False, 'fatal': text[:800], 'attempts': attempt,
                        'hint': 'not a cold-start error; check the endpoint log '
                                'at ~/.globus_compute/<name>/endpoint.log on the '
                                'login node, and qstat -u $USER for a rejected qsub'}
            left = int(deadline - time.monotonic())
            print(f'  attempt {attempt}: not ready yet ({text[:90]}); '
                  f'retrying in {int(wait)}s, {left}s left', flush=True)
            time.sleep(min(wait, max(0, deadline - time.monotonic())))
            wait = min(wait * 2, timeout / 4)
        finally:
            if ex is not None:
                try:
                    ex.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
    return {'warm': False, 'timed_out_after': timeout, 'attempts': attempt,
            'cold_errors': seen[-5:]}


if __name__ == '__main__':
    ap = argparse.ArgumentParser(prog='warm_endpoint')
    ap.add_argument('config')
    ap.add_argument('--timeout', type=float, default=1800.0,
                    help='total seconds to keep retrying (default 1800)')
    ap.add_argument('--backoff', type=float, default=15.0)
    ap.add_argument('--task-timeout', type=float, default=1500.0,
                    help='seconds to wait for the probe task once submitted; '
                         'a PBS queue wait is the normal case, so keep this large')
    a = ap.parse_args()
    out = warm(a.config, timeout=a.timeout, backoff=a.backoff,
               task_timeout=a.task_timeout)
    print(json.dumps(out, indent=1, default=str))
    sys.exit(0 if out.get('warm') or out.get('skipped') else 1)
