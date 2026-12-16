"""Browse shelves + the three inspection views, on localhost only.

Deliberately NOT inheriting PaperAgent's documented trap: its PAGE is one raw
string built at import, so editing serve_dashboard.py needs a full relaunch. Here
the page is rendered per request, so a reload picks up edits.
"""
from __future__ import annotations

import json
import pathlib
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import (campaigns as campaigns_mod, cards, drift, emit, hpcverify,
               install as install_mod, pack, retrieve, servers, store,
               subjects as subjects_mod, usagelog)

try:  # soft on purpose: see the note in gaps.py about stacked PRs
    from . import drills as drills_mod
except Exception:  # pragma: no cover
    drills_mod = None
try:
    from . import gaps as gaps_mod
except Exception:  # pragma: no cover
    gaps_mod = None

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
<span class="tab" data-v="apis">APIs</span>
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
<span id="packwrap" title="download this shelf's tools as a skill pack">
<select id="packtier">
<option value="ready">ready only</option>
<option value="">every tier</option>
</select>
<button id="packbtn" onclick="getpack()">Download skills</button>
</span>
</header><main id="main">loading…</main>
<div id="modal" onclick="if(event.target.id=='modal')close_()"><div id="box"></div></div>
<script>
let D={cards:[],usage:[],board:{},stats:{}}, V='library';

function getpack(){
  // Pack whatever the current filter shows, so the button means the same thing
  // as the screen. Sending keys explicitly -- rather than only a subject -- keeps
  // a search-narrowed shelf packable.
  const keys = visible_keys();
  if(!keys.length){ alert('No tools on screen to pack.'); return; }
  const tier = document.getElementById('packtier').value;
  const qs = keys.map(k=>'key='+encodeURIComponent(k)).join('&')
           + (tier ? '&tier='+encodeURIComponent(tier) : '')
           + '&subject='+encodeURIComponent(pack_name());
  const b = document.getElementById('packbtn');
  b.disabled = true; b.textContent = 'Building…';
  // Fetch rather than navigate, so a no-match reply is shown instead of
  // dumping a JSON error into a blank tab.
  fetch('/api/pack?'+qs).then(async r=>{
    const ct = r.headers.get('Content-Type')||'';
    if(!ct.includes('gzip')){ alert((await r.json()).error || 'pack failed'); return; }
    const miss = JSON.parse(r.headers.get('X-Pack-Missing')||'[]');
    const blob = await r.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = (r.headers.get('Content-Disposition')||'').split('filename="')[1]
                 ?.replace('"','') || 'skills.tar.gz';
    a.click(); URL.revokeObjectURL(a.href);
    const n = r.headers.get('X-Pack-Tools');
    const tiers = r.headers.get('X-Pack-Tiers');
    // Say what was left out: a pack short of the shelf must not look complete.
    alert(n+' tool(s) packed '+tiers
          + (keys.length-Number(n) ? '\n\n'+(keys.length-Number(n))
             +' of '+keys.length+' on screen were excluded by the tier filter.' : '')
          + (miss.length ? '\n\nNot in the corpus: '+miss.join(', ') : ''));
  }).catch(e=>alert('pack failed: '+e))
   .finally(()=>{ b.disabled=false; b.textContent='Download skills'; });
}
const esc=s=>(s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
function pills(c){let p=[];
 if(c.preference_count)p.push('<span class="pill pin">pinned</span>');
 if(c.drifted)p.push('<span class="pill warn">drifted</span>');
 if(c.archived)p.push('<span class="pill bad">archived</span>');
 if(c.unresolved)p.push('<span class="pill bad">unresolved</span>');
 if(c.pinned_sha)p.push('<span class="pill ok">pinned sha</span>');
 else if(!c.unresolved)p.push('<span class="pill warn">unverified</span>');
 if(c.has_local)p.push('<span class="pill">local</span>');
 if(c.api_calls)p.push('<span class="pill ok">'+c.api_calls+' callables</span>');
 else if(c.api_read)p.push('<span class="pill">no public API found</span>');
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
function current_list(){
  // The SAME filter render() applies to the library view, factored out so the
  // pack button cannot drift from what is on screen.
  const q=document.getElementById('q').value.trim().toLowerCase();
  let l=D.cards;
  if(q)l=l.filter(c=>(c.name+' '+(c.hook||'')+' '+c.key).toLowerCase().includes(q));
  return l;
}
function visible_keys(){ return current_list().map(c=>c.key); }
function pack_name(){
  // Name the pack after the shelf when every visible card shares one subject,
  // else after the search, else just 'skills'.
  const l=current_list(), subs=new Set(l.map(c=>c.subject||'unsorted'));
  if(subs.size===1) return [...subs][0];
  const q=document.getElementById('q').value.trim().toLowerCase().replace(/[^a-z0-9]+/g,'-');
  return q || 'skills';
}
function render(){const m=document.getElementById('main');
 document.getElementById('packwrap').style.display = (V==='library') ? '' : 'none';
 if(V==='library'){
  let l=current_list();
  m.innerHTML='<div class="muted">'+D.stats.total+' cards · '+D.stats.pinned+
   ' pinned · '+D.stats.drifted+' drifted · '+(D.stats.with_local||0)+
   ' with a local checkout</div>'+shelves(l);}
 else if(V==='apis'){
  m.innerHTML='<div class="muted">Loading…</div>';
  fetch('/api/apis').then(r=>r.json()).then(d=>{
   const q=(document.getElementById('q').value||'').toLowerCase();
   const rows=d.rows.filter(r=>!q||(r.name||'').toLowerCase().includes(q)||
                               (r.subject||'').toLowerCase().includes(q));
   m.innerHTML='<div class="muted">'+d.extracted+' of '+d.total_cards+
    ' cards have had their source read; '+d.with_callables+
    ' expose a public API. Signatures come from the commit named, and say nothing '+
    'about whether the install recipe runs anywhere. Click a row for the full surface.</div>'+
    '<table><tr><th>package</th><th>shelf</th><th>callables</th><th>CLI</th>'+
    '<th>examples</th><th>read at</th></tr>'+
    rows.map(r=>'<tr><td><a href="#" onclick="open_(\''+r.key+'\');return false">'+
      esc(r.name||r.key)+'</a></td><td class="muted">'+esc(r.subject||'')+
      '</td><td>'+r.callables+'</td><td>'+r.cli+'</td><td>'+r.examples+
      '</td><td class="muted"><code>'+esc(r.sha)+'</code></td></tr>').join('')+
    '</table>';});}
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
  '<h3>Shelf</h3><p><select id="ed_subject">'+
    Object.keys(D.subject_labels||{}).concat(['unsorted']).map(s=>
      '<option value="'+esc(s)+'"'+(((c.subject||'unsorted')===s)?' selected':'')+'>'+
      esc((D.subject_labels||{})[s]||s)+'</option>').join('')+
   '</select> <button onclick="save_subject(\''+c.key+'\')">Move</button> '+
   '<span class="muted">'+esc(c.subject_source==='manual'?'set by you':(c.subject_why||''))+'</span></p>'+
  '<h3>Should we use this?</h3>'+
   '<p>'+['use','trial','avoid','undecided'].map(v=>
     '<label style="margin-right:12px"><input type="radio" name="verdict" value="'+v+'"'+
     (((c.review||{}).verdict||'undecided')===v?' checked':'')+'> '+v+'</label>').join('')+'</p>'+
   '<p><textarea id="ed_reason" rows="2" style="width:100%" placeholder="why - this is shown in the skill">'+
     esc((c.review||{}).reason||'')+'</textarea></p>'+
   '<p><button onclick="save_review(\''+c.key+'\')">Save verdict</button> '+
    '<span class="muted">A judgement, not a verification. Appears in the emitted skill.</span></p>'+
  '<h3>User reviews <span class="muted">(reports from people who ran it)</span></h3>'+
   ((c.reviews||[]).length
     ? (c.reviews||[]).map(r=>
         '<p style="margin:4px 0;border-left:3px solid '+
         (r.verdict==='do_not_use'?'#c00':r.verdict==='caveat'?'#c80':'#090')+
         ';padding-left:8px"><b>'+esc(r.verdict||'')+'</b> &mdash; '+esc(r.author||'')+
         (r.at?' <span class="muted">('+esc(String(r.at).slice(0,10))+')</span>':'')+
         (r.machine?' <span class="muted">on '+esc(r.machine)+'</span>':'')+
         (r.used_for?' <span class="muted">for '+esc(r.used_for)+'</span>':'')+
         (r.text?'<br>'+esc(r.text):'')+'</p>').join('')
     : '<p class="muted">No user has reported on this tool yet.</p>')+
   '<p><input id="rv_author" placeholder="your name - required" style="width:30%"> '+
    '<input id="rv_machine" placeholder="machine (e.g. aurora)" style="width:28%"> '+
    '<input id="rv_for" placeholder="what you used it for" style="width:36%"></p>'+
   '<p>'+['worked','caveat','do_not_use'].map(v=>
     '<label style="margin-right:12px"><input type="radio" name="uverdict" value="'+v+'"'+
     (v==='worked'?' checked':'')+'> '+v+'</label>').join('')+'</p>'+
   '<p><textarea id="rv_text" rows="2" style="width:100%" placeholder="what happened when you '+
    'ran it - this is shown in the skill"></textarea></p>'+
   '<p><button onclick="save_user_review(\''+c.key+'\')">Add review</button> '+
    '<span class="muted">Adds to the list above; it never replaces anyone else\'s. '+
    'A do_not_use report is shown at the TOP of the emitted skill.</span></p>'+
  '<h3>Capability (one sentence, used for retrieval)</h3>'+
   '<p><textarea id="ed_cap" rows="2" style="width:100%">'+esc(c.capability||'')+'</textarea> '+
    '<button onclick="save_field(\''+c.key+'\',\'capability\',\'ed_cap\')">Save</button></p>'+
  '<h3>Notes appended to the skill</h3>'+
   '<p class="muted">Edit this, not the SKILL.md file - the file is regenerated on every emit, so a direct edit is discarded.</p>'+
   '<p><textarea id="ed_add" rows="4" style="width:100%" placeholder="gotchas, correct invocation, what the README gets wrong...">'+
     esc(c.skill_addendum||'')+'</textarea> '+
    '<button onclick="save_field(\''+c.key+'\',\'skill_addendum\',\'ed_add\')">Save &amp; re-emit</button></p>'+
  '<p id="saved" class="muted"></p>'+
  '<p><button onclick="document.getElementById(\'sk\').style.display=\'block\'">Show emitted SKILL.md</button> '+
  '<button onclick="close_()">Close</button></p>'+
  '<pre id="sk" style="display:none">'+esc(d.skill)+'</pre>'+
  api_html(c)+
  '<h3>Card</h3><pre>'+esc(JSON.stringify(c,null,1))+'</pre>';
 document.getElementById('modal').style.display='block';});}
function api_html(c){
 const a=c.api||{};
 if(a.error)return '<h3>What you can call</h3><p class="muted">Not extracted: '+esc(a.error)+'</p>';
 if(!a.sha)return '<h3>What you can call</h3><p class="muted">Not extracted yet. '+
   'Run <code>python3 -m repoagent api '+esc(c.key)+'</code> to read the real '+
   'signatures from the pinned commit.</p>';
 let h='<h3>What you can call</h3><p class="muted">Read from source at <code>'+
   esc((a.sha||'').slice(0,12))+'</code>'+(a.package_root?' · package <code>'+esc(a.package_root)+'</code>':'')+
   ' · this says nothing about whether the install recipe works on any machine.</p>';
 if((a.cli||[]).length){h+='<p><b>Command line</b></p><ul>'+
   a.cli.map(x=>'<li><code>'+esc(x)+'</code></li>').join('')+'</ul>';}
 (a.modules||[]).forEach(m=>{
   const fs=m.functions||[],cs=m.classes||[];
   if(!fs.length&&!cs.length)return;
   h+='<p><b><code>'+esc((m.path||'').replace(/\//g,'.').replace(/\.py$/,''))+'</code></b></p><ul>';
   fs.forEach(f=>{h+='<li><code>'+esc(f.signature)+'</code>'+
     (f.doc?'<br><span class="muted">'+esc(f.doc)+'</span>':'')+'</li>';});
   cs.forEach(k=>{h+='<li>class <code>'+esc(k.name)+'</code>'+
     (k.doc?' <span class="muted">'+esc(k.doc)+'</span>':'')+
     ((k.methods||[]).length?'<ul>'+k.methods.map(me=>'<li><code>'+esc(me)+'</code></li>').join('')+'</ul>':'')+'</li>';});
   h+='</ul>';});
 if((a.examples||[]).length){h+='<p><b>Usage, from the project\'s own README</b></p>'+
   a.examples.map(e=>'<pre>'+esc(e)+'</pre>').join('');}
 if(!(a.cli||[]).length&&!(a.modules||[]).length)
   h+='<p class="muted">A commit was read but no public Python surface was found '+
      '(not a Python package, or its entry points sit deeper than the files read).</p>';
 return h;}
function post_(path,body,then){fetch(path,{method:'POST',
  headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
 .then(r=>r.json()).then(d=>{
   const el=document.getElementById('saved');
   if(!d.ok){if(el)el.textContent='FAILED: '+(d.error||'unknown');return;}
   if(el)el.textContent='saved'+(d.reemitted?' and re-emitted '+d.reemitted.split('/_skills/').pop():'')
     +(d.reemit_error?' (re-emit FAILED: '+d.reemit_error+')':'');
   if(then)then(d);
   fetch('/api/data').then(r=>r.json()).then(x=>{D=x;render();});});}
function save_subject(k){post_('/api/card/subject',
  {key:k,subject:document.getElementById('ed_subject').value});}
function save_review(k){const v=document.querySelector('input[name=verdict]:checked');
  post_('/api/card/review',{key:k,verdict:v?v.value:'undecided',
    reason:document.getElementById('ed_reason').value});}
function save_user_review(k){
  const v=document.querySelector('input[name=uverdict]:checked');
  const a=document.getElementById('rv_author').value.trim();
  if(!a){alert('A review needs your name. An unattributed report is a rumour.');return;}
  post_('/api/card/user-review',{key:k,author:a,verdict:v?v.value:'worked',
    text:document.getElementById('rv_text').value,
    used_for:document.getElementById('rv_for').value,
    machine:document.getElementById('rv_machine').value},
    ()=>{document.getElementById('rv_text').value='';
         document.getElementById('rv_for').value='';});}
function save_field(k,f,id){post_('/api/card/edit',
  {key:k,field:f,value:document.getElementById(id).value});}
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
        'api_read': bool((c.get('api') or {}).get('sha')),
        'api_calls': (((c.get('api') or {}).get('counts') or {}).get('functions', 0)
                      + ((c.get('api') or {}).get('counts') or {}).get('classes', 0)
                      + len((c.get('api') or {}).get('cli') or [])),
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

        def do_POST(self):
            import datetime
            u = urlparse(self.path)
            try:
                n = int(self.headers.get('Content-Length') or 0)
                payload = json.loads(self.rfile.read(n) or b'{}')
            except Exception as e:                              # noqa: BLE001
                return self._send(json.dumps({'ok': False,
                                              'error': f'bad body: {e}'}).encode(),
                                  'application/json')
            key = payload.get('key')
            card = store.get(cfg, key) if key else None
            if not card:
                return self._send(json.dumps(
                    {'ok': False, 'error': f'no card {key!r}'}).encode(),
                    'application/json')
            now = datetime.date.today().isoformat()
            patch = {'kind': card['kind'], 'origin': card['origin'], 'key': key}

            if u.path == '/api/card/subject':
                want = payload.get('subject') or subjects_mod.UNSORTED
                known = set(subjects_mod.load(cfg)) | {subjects_mod.UNSORTED}
                if want not in known:
                    return self._send(json.dumps(
                        {'ok': False, 'error': f'unknown subject {want!r}',
                         'known': sorted(known)}).encode(), 'application/json')
                # Marked 'manual' so `subjects --classify` will not overwrite it.
                patch.update({'subject': want, 'subject_source': 'manual',
                              'subject_why': 'set from the dashboard',
                              'subject_confidence': 'manual'})
            elif u.path == '/api/card/review':
                verdict = payload.get('verdict')
                if verdict not in ('use', 'avoid', 'trial', 'undecided'):
                    return self._send(json.dumps(
                        {'ok': False, 'error': 'verdict must be use|avoid|trial|undecided'}
                    ).encode(), 'application/json')
                if verdict == 'undecided' and not (payload.get('reason') or '').strip():
                    patch['review'] = store.CLEAR
                else:
                    patch['review'] = {'verdict': verdict,
                                       'reason': (payload.get('reason') or '').strip(),
                                       'at': now}
            elif u.path == '/api/card/user-review':
                # Distinct from /api/card/review, which is the CURATOR's single
                # verdict. This one is a report from somebody who ran the tool,
                # it is attributed, and many of them accumulate.
                try:
                    rev = cards.user_review(
                        author=payload.get('author') or '',
                        verdict=payload.get('verdict') or '',
                        text=payload.get('text') or '',
                        used_for=payload.get('used_for') or '',
                        machine=payload.get('machine') or '')
                except ValueError as e:
                    return self._send(json.dumps(
                        {'ok': False, 'error': str(e)}).encode(), 'application/json')
                patch['reviews'] = [rev]      # store._merge APPENDS this key
            elif u.path == '/api/card/edit':
                field = payload.get('field')
                if field not in ('capability', 'skill_addendum'):
                    return self._send(json.dumps(
                        {'ok': False,
                         'error': 'field must be capability|skill_addendum'}).encode(),
                        'application/json')
                val = (payload.get('value') or '').strip()
                # Empty means ERASE here, not 'no opinion': a curator clearing
                # a note in the GUI must actually remove it.
                patch[field] = val or store.CLEAR
            else:
                return self._send(json.dumps({'ok': False, 'error': 'no such route'}
                                             ).encode(), 'application/json')

            store.upsert(cfg, [patch], source='dashboard')
            updated = store.get(cfg, key)
            out = {'ok': True, 'key': key}
            # Re-emit so the SKILL.md on disk matches the card that was just
            # edited; otherwise the agent-facing file silently lags the GUI.
            if payload.get('reemit', True):
                try:
                    everything = store.read_cards(cfg)
                    r = emit.write(cfg, updated, corpus=everything)
                    out['reemitted'] = r['path']
                    out['lint_problems'] = r['lint_problems']
                except Exception as e:                          # noqa: BLE001
                    out['reemit_error'] = f'{type(e).__name__}: {e}'
            for f in ('subject', 'subject_source', 'review', 'capability',
                      'skill_addendum'):
                out[f] = updated.get(f)
            return self._send(json.dumps(out, default=str).encode(),
                              'application/json')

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
            if u.path == '/api/pack':
                # Build a skill pack and hand back the tarball itself, so a user
                # can take a domain's tools away in one file. Same code path as
                # tools/skillpack.py, so the download matches the CLI's output.
                import tempfile
                keys = [k for k in (q.get('key') or []) if k]
                subject = (q.get('subject') or [''])[0]
                tier_filter = [t for t in (q.get('tier') or []) if t]
                machine = (q.get('machine') or ['aurora'])[0]
                if subject and not keys:
                    keys = [c['key'] for c in store.read_cards(cfg)
                            if subject in (c.get('subjects') or [])]
                if not keys:
                    return self._send(
                        b'{"error":"give at least one key= or a subject= that matches cards"}',
                        'application/json')
                if tier_filter:
                    # Filter BEFORE building, so an excluded tool is absent from the
                    # pack rather than present-but-unlisted.
                    keys = [k for k in keys
                            if (c := store.get(cfg, k))
                            and pack.tier_of(c, machine) in tier_filter]
                    if not keys:
                        return self._send(
                            json.dumps({'error': 'no card matched that tier',
                                        'tiers': pack.ORDER}).encode(),
                            'application/json')
                name = subject or 'skills'
                with tempfile.TemporaryDirectory() as td:
                    r = pack.build(cfg, keys, pathlib.Path(td) / name, name=name,
                                   machine=machine, tarball=True)
                    blob = pathlib.Path(r['tarball']).read_bytes()
                    # Take the name pack.build actually chose rather than
                    # rebuilding it here, or the two drift apart.
                    fname = pathlib.Path(r['tarball']).name
                self.send_response(200)
                self.send_header('Content-Type', 'application/gzip')
                self.send_header('Content-Disposition', f'attachment; filename="{fname}"')
                # The manifest rides along in headers so a caller sees what it got
                # without unpacking: a pack short of what was asked for must say so.
                self.send_header('X-Pack-Tools', str(r['tools']))
                self.send_header('X-Pack-Tiers', json.dumps(r['by_tier']))
                self.send_header('X-Pack-Missing', json.dumps(r['missing']))
                self.send_header('Content-Length', str(len(blob)))
                self.end_headers()
                return self.wfile.write(blob)
            if u.path == '/api/apis':
                corpus = store.read_cards(cfg)
                rows = []
                for c in corpus:
                    a = c.get('api') or {}
                    if not a.get('sha'):
                        continue
                    n = ((a.get('counts') or {}).get('functions', 0)
                         + (a.get('counts') or {}).get('classes', 0))
                    rows.append({'key': c['key'], 'name': c.get('name'),
                                 'subject': c.get('subject'),
                                 'callables': n, 'cli': len(a.get('cli') or []),
                                 'examples': len(a.get('examples') or []),
                                 'sha': (a.get('sha') or '')[:12]})
                rows.sort(key=lambda r: -(r['callables'] + r['cli']))
                return self._send(json.dumps(
                    {'extracted': len(rows),
                     'total_cards': len(corpus),
                     'with_callables': len([r for r in rows if r['callables'] or r['cli']]),
                     'rows': rows}, default=str).encode(), 'application/json')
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
            if u.path == '/api/campaigns':
                # (2) Compile the tool list for a campaign. Read-only here: this
                # reports what a campaign COVERS and which members are proven, so
                # the split between "in the campaign" and "trustworthy" stays
                # visible instead of being silently merged.
                data = campaigns_mod.load(cfg)
                want = (q.get('name') or [''])[0]
                if want:
                    try:
                        r = campaigns_mod.resolve(cfg, want)
                    except SystemExit as e:
                        return self._send(json.dumps({'error': str(e)}).encode(),
                                          'application/json')
                    return self._send(json.dumps(r, default=str).encode(),
                                      'application/json')
                return self._send(json.dumps(
                    {'campaigns': sorted(data.keys()),
                     'detail': 'add ?name=<campaign> for its resolved members'},
                    default=str).encode(), 'application/json')
            if u.path == '/api/provision':
                # (3) Is this tool ALREADY on the machine, and if not, what would
                # installing it run? Never installs: a GET that changes a cluster
                # is a trap, and the steps are returned so a human can read them
                # BEFORE anything executes. unsafe_steps is reported alongside,
                # because "what it would run" is only useful next to "what about
                # that is dangerous".
                key = (q.get('key') or [''])[0]
                machine = (q.get('machine') or ['aurora'])[0]
                if not key:
                    return self._send(json.dumps(
                        {'error': 'key is required',
                         'hint': 'try /api/provision?key=git:github.com/owner/repo'
                                 '&machine=aurora'}).encode(), 'application/json')
                card = store.by_key(cfg).get(key)
                if not card:
                    return self._send(json.dumps(
                        {'error': f'no card for {key}'}).encode(),
                        'application/json')
                plat = (card.get('platforms') or {}).get(machine) or {}
                v = plat.get('verified_on')
                tier = v.get('tier') if isinstance(v, dict) else None
                iv = plat.get('interpreter_verified') or {}
                try:
                    built = install_mod.build_script(card, machine=machine)
                    steps = built.get('steps') if isinstance(built, dict) else None
                except Exception as e:  # a card may carry no recipe at all
                    built, steps = {'error': f'{type(e).__name__}: {e}'}, None
                unsafe = install_mod.unsafe_steps(steps or []) if steps else []
                return self._send(json.dumps({
                    'key': key, 'machine': machine,
                    'already_installed': {
                        'interpreter_recorded': iv.get('python') or '',
                        'import_verified': iv.get('imports') or '',
                        'checked_on': iv.get('checked_on') or '',
                        'meaning': ('An interpreter recorded here means something '
                                    'imported this tool on this machine. It does '
                                    'NOT mean the tool still works today.'),
                    },
                    'verification': {'tier': tier,
                                     'blocked': plat.get('blocked') or ''},
                    'would_run': steps,
                    'unsafe_steps': unsafe,
                    'this_endpoint_installs_nothing': True,
                }, default=str).encode(), 'application/json')
            if u.path == '/api/drills':
                # Transparency surface for the tag-team loop: which skills a weak
                # model was asked to use, what it claimed, and what a reader
                # concluded -- kept apart on purpose.
                if drills_mod is None:
                    return self._send(json.dumps(
                        {'unavailable': 'the drills module is not installed in '
                                        'this build'}).encode(),
                        'application/json')
                data = drills_mod.load(cfg)
                rows = data.get('drills', [])
                want = (q.get('id') or [''])[0]
                if want:
                    rows = [d for d in rows if d.get('id') == want]
                return self._send(json.dumps({
                    'drills': [{
                        'id': d.get('id'), 'skill': d.get('skill_key'),
                        'model': d.get('model'), 'model_input': d.get('model_input'),
                        'machine': d.get('machine'), 'opened': d.get('opened'),
                        'closed': d.get('closed'),
                        'fixes': d.get('card_fixes', []),
                        'progress': drills_mod.progress(d),
                    } for d in rows],
                    'unreadable': data.get('unreadable'),
                }, default=str).encode(), 'application/json')
            if u.path == '/api/gaps':
                if gaps_mod is None:
                    return self._send(json.dumps(
                        {'unavailable': 'the gaps module is not installed in '
                                        'this build'}).encode(),
                        'application/json')
                g = gaps_mod.load(cfg) if hasattr(gaps_mod, 'load') else {}
                return self._send(json.dumps(g, default=str).encode(),
                                  'application/json')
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
