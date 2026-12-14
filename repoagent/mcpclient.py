"""Minimal MCP client over FastMCP's streamable HTTP transport. Stdlib only.

loam starts `mcp_server.py` as a local subprocess and derives
`http://<host>:<port>/mcp` (launcher.py:23-35; default 127.0.0.1:8000). We speak
to that directly rather than depending on the `mcp`/`fastmcp` packages, which are
not importable in this python3.

Protocol: JSON-RPC 2.0 over POST. initialize -> notifications/initialized ->
tools/call. The server may answer as plain JSON or as an SSE frame
(`event: message\\ndata: {...}`), so both are parsed. A session id, when the
server issues one, comes back in the Mcp-Session-Id header and must be echoed.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

PROTOCOL_VERSION = '2025-06-18'


class McpError(RuntimeError):
    pass


class McpUnavailable(McpError):
    """No server listening, or the handshake never completed.

    Distinct from McpError on purpose: a nightly sweep must no-op cleanly when
    no allocation is up, not fail loudly.
    """


def _parse(body: bytes) -> dict:
    text = body.decode('utf-8', errors='replace').strip()
    if not text:
        raise McpError('empty response')
    if text.startswith('{'):
        return json.loads(text)
    # SSE frame(s): take the last data: line, which carries the result.
    payloads = [ln[5:].strip() for ln in text.splitlines()
                if ln.startswith('data:')]
    if not payloads:
        raise McpError(f'unparseable response: {text[:200]}')
    return json.loads(payloads[-1])


class Client:
    def __init__(self, url: str, timeout: float = 180.0):
        self.url = url
        self.timeout = timeout
        self.session_id: str | None = None
        self._next_id = 0
        self._ready = False

    # --- transport ---------------------------------------------------
    def _post(self, payload: dict, expect_reply: bool = True) -> dict | None:
        data = json.dumps(payload).encode()
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json, text/event-stream',
            'MCP-Protocol-Version': PROTOCOL_VERSION,
        }
        if self.session_id:
            headers['Mcp-Session-Id'] = self.session_id
        req = urllib.request.Request(self.url, data=data, headers=headers,
                                     method='POST')
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                sid = r.headers.get('Mcp-Session-Id')
                if sid:
                    self.session_id = sid
                body = r.read()
        except urllib.error.HTTPError as e:
            raise McpError(f'HTTP {e.code}: {e.read()[:300].decode(errors="replace")}')
        except urllib.error.URLError as e:
            raise McpUnavailable(f'cannot reach {self.url}: {e.reason}')
        except (TimeoutError, OSError) as e:
            raise McpUnavailable(f'cannot reach {self.url}: {e}')
        if not expect_reply:
            return None
        msg = _parse(body)
        if 'error' in msg:
            err = msg['error']
            raise McpError(f"{err.get('code')}: {err.get('message')}")
        return msg.get('result')

    def _rpc(self, method: str, params: dict | None = None):
        self._next_id += 1
        return self._post({'jsonrpc': '2.0', 'id': self._next_id,
                           'method': method, 'params': params or {}})

    # --- lifecycle ---------------------------------------------------
    def connect(self) -> dict:
        res = self._rpc('initialize', {
            'protocolVersion': PROTOCOL_VERSION,
            'capabilities': {},
            'clientInfo': {'name': 'repoagent', 'version': '0.1.0'},
        }) or {}
        self._post({'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                   expect_reply=False)
        self._ready = True
        return res

    def list_tools(self) -> list[str]:
        if not self._ready:
            self.connect()
        res = self._rpc('tools/list') or {}
        return [t['name'] for t in res.get('tools', [])]

    def call(self, name: str, arguments: dict | None = None):
        """Call a tool and return its parsed payload.

        NOTE: loam's server registers every tool with additionalProperties: True
        and SILENTLY DROPS unknown kwargs (mcp_server.py:42-63). Passing e.g.
        queue="debug" is accepted and thrown away with no error, so a caller must
        never infer that an argument took effect.
        """
        if not self._ready:
            self.connect()
        res = self._rpc('tools/call', {'name': name,
                                       'arguments': arguments or {}}) or {}
        if res.get('isError'):
            texts = [c.get('text', '') for c in res.get('content', [])]
            raise McpError('; '.join(t for t in texts if t) or 'tool error')
        if 'structuredContent' in res and res['structuredContent'] is not None:
            sc = res['structuredContent']
            # FastMCP wraps non-dict returns under "result"
            if isinstance(sc, dict) and set(sc) == {'result'}:
                return sc['result']
            return sc
        out = []
        for c in res.get('content', []):
            if c.get('type') == 'text':
                txt = c.get('text', '')
                try:
                    out.append(json.loads(txt))
                except json.JSONDecodeError:
                    out.append(txt)
        if not out:
            return None
        return out[0] if len(out) == 1 else out


def connect(url: str, timeout: float = 180.0) -> Client:
    c = Client(url, timeout)
    c.connect()
    return c
