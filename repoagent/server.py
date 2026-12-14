"""Browse shelves + the three inspection views, on localhost only.

Deliberately NOT inheriting PaperAgent's documented trap: its PAGE is one raw
string built at import, so editing serve_dashboard.py needs a full relaunch. Here
the page is rendered per request, so a reload picks up edits.
"""
from __future__ import annotations

import json
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import (cards, drift, emit, hpcverify, retrieve, servers, store,
               subjects as subjects_mod, usagelog)

PAGE = r'''<!doctype html><html><head><meta charset="utf-8">
<title>RepoAgent</title><style>
*{box-sizing:border-box}
body{margin:0;background:#0d1117;color:#e6edf3;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header{position:sticky;top:0;background:#161b22;border-bottom:1px solid #30363d;padding:10px 18px;display:flex;gap:14px;align-items:center;z-index:9}
h1{font-size:15px;margin:0;font-weight:600;letter-spacing:.3px}
.tab{padding:5px 11px;border-radius:6px;cursor:pointer;color:#8b949e;font-size:13px}
.tab.on{background:#21262d;color:#e6edf3}
#q{margin-left:auto;background:#0d1117;border:1px solid #30363d;color:#e6edf3;padding:6px 10px;border-radius:6px;width:280px}
main{padding:18px}
.shelf h2{font-size:12px;text-transform:uppercase;letter-spacing:.9px;color:#8b949e;margin:22px 0 9px}
.row{display:flex;gap:10px;overflow-x:auto;padding-bottom:6px}
.card{min-width:215px;max-width:215px;background:#161b22;border:1px solid #30363d;border-radius:9px;padding:11px;cursor:pointer}
.card:hover{border-color:#58a6ff}
.card .nm{font-weight:600;font-size:13px;word-break:break-word}
.card .hk{color:#8b949e;font-size:11.5px;margin-top:5px;max-height:52px;overflow:hidden}
.pill{display:inline-block;font-size:10px;padding:1px 6px;border-radius:9px;margin:5px 4px 0 0;border:1px solid #30363d;color:#8b949e}
.warn{border-color:#9e6a03;color:#e3b341}.bad{border-color:#f85149;color:#f85149}
.ok{border-color:#238636;color:#3fb950}.pin{border-color:#8957e5;color:#bc8cff}
table{width:100%;border-collapse:collapse;font-size:12.5px}
td,th{border-bottom:1px solid #21262d;padding:6px 8px;text-align:left;vertical-align:top}
th{color:#8b949e;font-weight:500;font-size:11px;text-transform:uppercase}
#modal{display:none;position:fixed;inset:0;background:#000a;z-index:20;overflow:auto}
#box{max-width:860px;margin:36px auto;background:#161b22;border:1px solid #30363d;border-radius:11px;padding:20px}
pre{background:#0d1117;border:1px solid #21262d;border-radius:7px;padding:12px;overflow:auto;font-size:11.5px;white-space:pre-wrap}
a{color:#58a6ff}button{background:#21262d;border:1px solid #30363d;color:#e6edf3;border-radius:6px;padding:5px 10px;cursor:pointer;font-size:12px}
.muted{color:#8b949e}
</style></head><body>
<header><h1>RepoAgent</h1>
<span class="tab on" data-v="library">Library</span>
<span class="tab" data-v="usage">Usage log</span>
<span class="tab" data-v="drift">Drift board</span>
<span class="tab" data-v="pins">Pins</span>
<span class="tab" data-v="verify">Verification</span>
<span class="tab" data-v="machines">Machines</span>
<select id="grp" title="how to group the shelves">
<option value="subject">by subject</option>
<option value="provenance">by provenance</option>
</select>
<input id="q" placeholder="task, e.g. rank binders by residence time">
</header><main id="main">loading…</main>
<div id="modal" onclick="if(event.target.id=='modal')close_()"><div id="box"></div></div>
<script>
let D={cards:[],usage:[],board:{},stats:{}}, V='library';
const esc=s=>(s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
function pills(c){let p=[];
 if(c.preference_count)p.push('<span class="pill pin">pinned</span>');
 if(c.drifted)p.push('<span class="pill warn">drifted</span>');
 if(c.archived)p.push('<span class="pill bad">archived</span>');
 if(c.unresolved)p.push('<span class="pill bad">unresolved</span>');
 if(c.pinned_sha)p.push('<span class="pill ok">pinned sha</span>');
 else if(!c.unresolved)p.push('<span class="pill warn">unverified</span>');
 if(c.has_local)p.push('<span class="pill">local</span>');
 if(c.subject_confidence==='weak')p.push('<span class="pill warn" title="'+
   esc(c.subject_why||'')+'">shelf: 1 term only</span>');
 if(c.subject_source==='manual')p.push('<span class="pill pin">shelf set by you</span>');
 (c.platforms||[]).forEach(x=>{const s=(c.platform_state||{})[x]||{};
   const cls={verified:'ok',partial:'warn',stale:'bad',unverified:'',legacy:'',declared:''}[s.state]||'';
   const mark={verified:' \u2713t'+s.tier,partial:' \u25d4t'+s.tier,stale:' stale',
               unverified:' \u2717',legacy:' ?',declared:''}[s.state]||'';
   p.push('<span class="pill '+cls+'">'+esc(x)+mark+'</span>');});
 return p.join('');}
function shelves(list){
 const mode=(document.getElementById('grp')||{}).value||'subject';
 const g={};list.forEach(c=>{
   const k = mode==='subject'
     ? ((D.subject_labels||{})[c.subject] || c.subject || 'unsorted')
     : (c.provenance||'other');
   (g[k]=g[k]||[]).push(c)});
 return Object.keys(g).sort().map(k=>'<div class="shelf"><h2>'+esc(k)+' · '+g[k].length+
  '</h2><div class="row">'+g[k].map(c=>'<div class="card" onclick="open_(\''+c.key+'\')">'+
  '<div class="nm">'+esc(c.name)+'</div><div class="hk">'+esc(c.hook||'')+'</div>'+pills(c)+
  '</div>').join('')+'</div></div>').join('');}
function render(){const m=document.getElementById('main');
 if(V==='library'){const q=document.getElementById('q').value.trim().toLowerCase();
  let l=D.cards;if(q)l=l.filter(c=>(c.name+' '+(c.hook||'')+' '+c.key).toLowerCase().includes(q));
  m.innerHTML='<div class="muted">'+D.stats.total+' cards · '+D.stats.pinned+
   ' pinned · '+D.stats.drifted+' drifted · '+(D.stats.with_local||0)+
   ' with a local checkout</div>'+shelves(l);}
 else if(V==='usage'){m.innerHTML='<table><tr><th>when</th><th>agent</th><th>task</th><th>served</th><th>sha</th><th>warnings at serve</th></tr>'+
  D.usage.map(u=>'<tr><td class="muted">'+esc((u.at||'').replace('T',' ').slice(0,19))+'</td><td>'+esc(u.agent)+
  '</td><td>'+esc(u.task)+'</td><td>'+esc(u.origin||(u.served?'':'MISS'))+'</td><td class="muted">'+
  esc((u.sha_served||'').slice(0,10))+'</td><td>'+(u.warnings_at_serve||[]).length+'</td></tr>').join('')+'</table>';}
 else if(V==='drift'){const b=D.board;m.innerHTML=Object.keys(b).map(k=>
  '<div class="shelf"><h2>'+esc(k)+' · '+(b[k]||[]).length+'</h2><pre>'+
  esc(JSON.stringify(b[k],null,1).slice(0,4000))+'</pre></div>').join('');}
 else if(V==='verify'){
  const rows=[];D.cards.forEach(c=>Object.keys(c.platform_state||{}).forEach(m=>{
    rows.push([c,m,c.platform_state[m]])}));
  const order={stale:0,unverified:1,partial:2,legacy:3,declared:4,verified:5};
  rows.sort((a,b)=>(order[a[2].state]??9)-(order[b[2].state]??9));
  m.innerHTML='<div class="muted">Tier 1 = installs and imports inside the allocation. '+
   'Tier 2 = plus a compute-node probe, zero GPUs. Tier 3 = real pinned-tile execution '+
   'via run_batch with the output contract enforced. A verification carries the sha it '+
   'was proven against, so it goes STALE when the pin moves rather than staying green.</div>'+
   '<table><tr><th>tool</th><th>machine</th><th>state</th><th>tier</th><th>installed</th>'+
   '<th>date</th><th>host</th><th>queue</th><th>sha proven</th><th>via</th></tr>'+
   rows.map(([c,mm,s])=>'<tr><td><a href="#" onclick="open_(\''+c.key+'\');return false">'+
    esc(c.name)+'</a></td><td>'+esc(mm)+'</td><td>'+
    '<span class="pill '+({verified:'ok',partial:'warn',stale:'bad'}[s.state]||'')+'">'+
    esc(s.state)+'</span></td><td>'+(s.tier||'')+'</td><td>'+
    (s.installed?'<span class="pill ok">yes</span>':'<span class="muted">no</span>')+
    '</td><td class="muted">'+esc(s.date||'')+'</td><td class="muted">'+esc(s.host||'')+
    '</td><td class="muted">'+esc(s.queue||'')+'</td><td class="muted">'+esc(s.sha||'')+
    '</td><td class="muted">'+esc(s.tool_used||'')+'</td></tr>').join('')+'</table>';}
 else if(V==='machines'){
  m.innerHTML='<div class="muted">Loading live server status…</div>';
  fetch('/api/servers').then(r=>r.json()).then(S=>{
   if(V!=='machines')return;
   m.innerHTML='<div class="muted">DEFINED is what the YAML says, readable with the '+
    'server down. ACTIVE is what a running server\'s pool_status() echoes from the '+
    'allocation it was STARTED with. They can disagree, and that disagreement is the '+
    'thing worth seeing.</div>'+
    '<table><tr><th>name</th><th>up</th><th>account</th><th>queue</th><th>nodes</th>'+
    '<th>walltime</th><th>mode</th><th>url</th><th>tools</th></tr>'+
    (S.servers||[]).map(r=>{const g=r.defined||{},a=(r.probe||{}).active||{};
     const cell=(k)=>{const d=g[k],v=a[k];
      if(v!==undefined&&String(v)!==String(d))
        return '<span class="pill bad">'+esc(String(v))+'</span> <span class="muted">yaml: '+esc(String(d))+'</span>';
      return esc(String(d===undefined?'':d));};
     return '<tr><td>'+esc(r.name)+'</td><td>'+(r.up?'<span class="pill ok">up</span>':
      '<span class="pill">down</span>')+'</td><td>'+cell('account')+'</td><td>'+cell('queue')+
      '</td><td>'+cell('nodes')+'</td><td>'+cell('walltime')+'</td><td class="muted">'+
      esc(g.launch_mode||'')+'</td><td class="muted">'+esc(r.url||'')+'</td><td>'+
      ((r.probe||{}).tool_count||'')+'</td></tr>'}).join('')+'</table>'+
    ((S.unconfigured_servers||[]).length?'<div class="shelf"><h2>answering, but no config here</h2><pre>'+
      esc(JSON.stringify(S.unconfigured_servers,null,1))+'</pre></div>':'')+
    '<div class="shelf"><h2>RepoAgent targets</h2><pre>'+esc(S.repoagent_targets||'(none)')+
    (S.targets_a_defined_server?'':'   \u26a0 not one of the configs above')+'</pre></div>';});}
 else {const l=D.cards.filter(c=>c.preference_count);
  m.innerHTML='<div class="muted">A pin BINDS for its task. If the pinned card cannot serve, the agent must report the escape hatch rather than substitute silently.</div>'+
  (l.length?shelves(l):'<p class="muted">No pins yet. Set one with: <code>python3 -m repoagent pref &lt;key&gt; "&lt;task phrase&gt;"</code></p>');}}
function open_(k){fetch('/api/card?key='+encodeURIComponent(k)).then(r=>r.json()).then(d=>{
 const c=d.card;document.getElementById('box').innerHTML='<h2 style="margin-top:0">'+esc(c.name)+'</h2>'+
  (c.url?'<p><a href="'+esc(c.url)+'" target="_blank">'+esc(c.origin)+' ↗</a></p>':'<p class="muted">'+esc(c.key)+'</p>')+
  '<p>'+esc(c.capability||'')+'</p>'+
  (d.warnings.length?'<pre>'+esc(d.warnings.join('\n\n'))+'</pre>':'')+
  '<p><button onclick="document.getElementById(\'sk\').style.display=\'block\'">Show emitted SKILL.md</button> '+
  '<button onclick="close_()">Close</button></p>'+
  '<pre id="sk" style="display:none">'+esc(d.skill)+'</pre>'+
  '<h3>Card</h3><pre>'+esc(JSON.stringify(c,null,1))+'</pre>';
 document.getElementById('modal').style.display='block';});}
function close_(){document.getElementById('modal').style.display='none';}
document.querySelectorAll('.tab').forEach(t=>t.onclick=()=>{
 document.querySelectorAll('.tab').forEach(x=>x.classList.remove('on'));
 t.classList.add('on');V=t.dataset.v;render();});
document.getElementById('q').oninput=()=>{if(V==='library')render()};
document.getElementById('grp').onchange=()=>{if(V==='library')render()};
fetch('/api/data').then(r=>r.json()).then(d=>{D=d;render()});
</script></body></html>'''


def _platform_state(c: dict) -> dict:
    """What each machine's recipe actually claims. The library view showed only
    the machine's NAME, so a recipe nobody has ever run looked identical to one
    proven on a tile - the exact confusion the card schema splits apart."""
    out = {}
    pinned = c.get('pinned_sha')
    for name, e in (c.get('platforms') or {}).items():
        # 'local' is a recipe harvested from the user's own ENVIRONMENTS.md, not a
        # machine the MCP verification path can reach. Calling it 'unverified'
        # cries wolf on something that was never in scope for a tier.
        if name == 'local':
            out[name] = {'state': 'declared',
                         'installed': bool((e.get('install_attempt') or {}).get('ok'))}
            continue
        v = e.get('verified_on')
        if isinstance(v, str):          # legacy free-text form
            out[name] = {'state': 'legacy', 'note': v}
            continue
        if not v:
            out[name] = {'state': 'unverified',
                         'installed': bool((e.get('install_attempt') or {}).get('ok'))}
            continue
        tier = int(v.get('tier') or 0)
        stale = bool(pinned and v.get('sha') and v['sha'] != pinned)
        out[name] = {
            'state': 'stale' if stale else ('verified' if tier >= cards.MAX_REACHABLE_TIER
                                            else 'partial'),
            'tier': tier, 'date': v.get('date'), 'host': v.get('host'),
            'queue': v.get('queue'), 'sha': (v.get('sha') or '')[:10],
            'tool_used': v.get('tool_used'),
            'installed': bool((e.get('install_attempt') or {}).get('ok')),
        }
    return out


def _summary(c: dict) -> dict:
    local = c.get('local') or {}
    kls = local.get('checkout_class')
    provenance = ('unresolved' if c.get('unresolved')
             else 'pinned & verified' if c.get('pinned_sha')
             else 'local checkouts' if local.get('canonical_path')
             else f"from {c.get('source') or 'unknown'}")
    return {
        'key': c['key'], 'name': c.get('name'), 'origin': c.get('origin'),
        'hook': cards.hook(c), 'provenance': provenance,
        'subject': c.get('subject') or subjects_mod.UNSORTED,
        'subject_confidence': c.get('subject_confidence'),
        'subject_why': c.get('subject_why'),
        'subject_source': c.get('subject_source'),
        'drifted': bool(c.get('drifted')), 'archived': bool(c.get('archived')),
        'unresolved': bool(c.get('unresolved')), 'pinned_sha': c.get('pinned_sha'),
        'has_local': bool(local.get('canonical_path')), 'checkout_class': kls,
        'platforms': sorted(c.get('platforms') or {}),
        'platform_state': _platform_state(c),
        'preference_count': len(c.get('preference') or {}),
    }


def make_handler(cfg):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body: bytes, ctype: str):
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == '/':
                return self._send(PAGE.encode(), 'text/html; charset=utf-8')
            if u.path == '/api/data':
                corpus = store.read_cards(cfg)
                return self._send(json.dumps({
                    'cards': [_summary(c) for c in corpus],
                    'usage': usagelog.read(cfg, limit=200),
                    'board': drift.board(cfg),
                    'stats': store.stats(cfg),
                    'subject_labels': {k: v.get('label', k) for k, v in
                                       subjects_mod.load(cfg).items()},
                }, default=str).encode(), 'application/json')
            if u.path == '/api/card':
                key = (q.get('key') or [''])[0]
                c = store.get(cfg, key)
                if not c:
                    return self._send(b'{"error":"not found"}', 'application/json')
                return self._send(json.dumps({
                    'card': c,
                    'warnings': cards.serve_warnings(c, cfg.get('drift_ttl_days', 7)),
                    'skill': emit.render(c, cfg),
                }, default=str).encode(), 'application/json')
            if u.path == '/api/subjects':
                sh = subjects_mod.shelves(cfg)
                return self._send(json.dumps(
                    {k: {'label': v['label'], 'count': len(v['cards'])}
                     for k, v in sh.items()}, default=str).encode(),
                    'application/json')
            if u.path == '/api/servers':
                # scan_ports is off: probing 60 ports on every tab switch is
                # slower than the page should ever be.
                return self._send(json.dumps(
                    servers.survey(cfg, scan_ports=False),
                    default=str).encode(), 'application/json')
            if u.path == '/api/verify-pending':
                return self._send(json.dumps(
                    {'pending': hpcverify.pending(cfg, (q.get('machine') or ['aurora'])[0])},
                    default=str).encode(), 'application/json')
            if u.path == '/api/find':
                task = (q.get('task') or [''])[0]
                res = retrieve.find(cfg, task, agent='dashboard', allow_live=False)
                return self._send(json.dumps(res, default=str).encode(),
                                  'application/json')
            self.send_error(404)
    return H


def serve(cfg, port: int | None = None, open_browser: bool = True):
    port = port or cfg.get('port', 8788)
    httpd = ThreadingHTTPServer(('127.0.0.1', port), make_handler(cfg))
    url = f'http://127.0.0.1:{port}/'
    print(f'RepoAgent browsing at {url}  (corpus: {cfg.corpus_dir})')
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
