/* Read-only console. All dynamic values are escaped; never execute API samples. */
'use strict';
const sections = [
 ['overview','Overview','System overview','Your engineering command center. Start with the evidence, then follow a trace.'],
 ['traffic','Live Traffic','Live traffic','Actual HTTP requests, grouped by route template. Refreshes every 10 seconds.'],
 ['apis','API Explorer','API explorer','Discovered from FastAPI routes and their actual OpenAPI contracts.'],
 ['performance','Performance','Performance','Observed latency distributions and slow endpoints.'],
 ['logs','Errors & Logs','Errors & logs','Sanitized error classifications. Raw messages and private payloads are deliberately excluded.'],
 ['traces','Distributed Tracing','Request tracing','Correlated internal spans in this modular monolith. Sampling makes coverage explicit.'],
 ['database','Database','Database operations','Statement timings and transaction requests; no SQL values collected.'],
 ['jobs','Background Jobs','Background jobs','Current durable queue state, with historical lifecycle evidence.'],
 ['ai','AI & LLM Intelligence','AI & LLM intelligence','Actual provider attempts, reported usage, and configurable cost estimates.'],
 ['search','Search & Retrieval','Search & retrieval','Local search operations and observed result counts.'],
 ['integrity','Data Integrity','Data integrity','Evidence from duplicate checks, idempotency and independent verification.'],
 ['security','Security & Access','Security & access','Protected console access, authentication, validation and authorization responses.'],
 ['infrastructure','Infrastructure Health','Infrastructure health','Current process and telemetry collector; unsupported utilization stays unavailable.'],
 ['architecture','Architecture Map','Architecture map','The system that exists in this repository. Click a component to inspect its role.'],
 ['slos','SLOs & Reliability','SLOs & reliability','Configurable targets evaluated against observed requests. This is not an uptime measurement.'],
 ['decisions','Engineering Decisions','Engineering decisions','Recorded decisions from this implementation; inferred history is labelled separately.'],
 ['configuration','System Configuration','System configuration','Safe operational settings. Credentials and operator identities are never returned.']
].filter(section => ['overview','traffic','apis','performance','logs','traces','database','jobs','ai','configuration'].includes(section[0]));
const $=id=>document.getElementById(id);
const esc=v=>String(v??'Unavailable').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt=(v,suffix='',digits=1)=>v==null?'Unavailable':`${Number(v).toLocaleString(undefined,{maximumFractionDigits:digits})}${suffix}`;
const when=v=>v?new Date(v*1000).toLocaleString():'Unavailable';
const json=v=>`<pre>${esc(JSON.stringify(v,null,2))}</pre>`;
const detail=(label,data)=>`<details><summary>${esc(label)}</summary>${json(data)}</details>`;
const empty=msg=>`<div class="empty">${esc(msg||'No observations in this time window. Generate application activity, then refresh. This does not establish zero traffic.')}</div>`;
const panel=(title,description,html)=>`<section class="panel"><h2>${esc(title)}</h2><p>${esc(description)}</p>${html}</section>`;
const card=(label,value,hint)=>`<article class="card"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div><small>${esc(hint)}</small></article>`;
let current='overview', live=true, busy=false, catalogueData=null, last=null, requestGeneration=0;
$('sections').innerHTML=sections.map((s,i)=>`<a href="#${s[0]}" data-section="${s[0]}"><span>${String(i+1).padStart(2,'0')}</span>${s[1]}</a>`).join('');
function params(){
 const p=new URLSearchParams({hours:$('hours').value==='custom'?'72':$('hours').value,bucket_minutes:$('bucket').value});
 if($('hours').value==='custom'){
  const start=Date.parse($('start').value),end=Date.parse($('end').value);
  if(!Number.isFinite(start)||!Number.isFinite(end)||start>=end) throw Error('Choose a valid start and end for the custom range.');
  p.set('start',start/1000);p.set('end',end/1000);
 }
 for(const id of ['route','method'])if($(id).value.trim())p.set(id,$(id).value.trim());
 if($('status').value)p.set('status_code',$('status').value);
 return p;
}
async function get(url){const r=await fetch(url,{credentials:'same-origin',cache:'no-store'});if(!r.ok){if([401,403,404].includes(r.status))throw Error('Engineering access is unavailable. Sign in with an explicitly authorized password or Google account.');throw Error(`Monitoring unavailable (HTTP ${r.status}). Product activity remains independent of monitoring.`);}return r.json();}
function chart(series,field,title,unit,description){
 if(!series.length)return panel(title,description,empty());
 const max=Math.max(...series.map(x=>x[field]||0),1),left=56,right=740,top=18,bottom=175;
 const first=series[0].timestamp,last=series.at(-1).timestamp,range=last-first||1;
 const x=b=>left+(b.timestamp-first)/range*(right-left),y=b=>bottom-(b[field]||0)/max*(bottom-top);
 const points=series.map(b=>`${x(b)},${y(b)}`).join(' ');
 return panel(title,`${description} Latest observed bucket: ${fmt(series.at(-1)[field],` ${unit}`)}. Hover or focus points for exact values.`,
 `<svg class="chart" viewBox="0 0 780 220" role="img" aria-label="${esc(title)}"><line x1="56" y1="175" x2="740" y2="175"/><line x1="56" y1="18" x2="56" y2="175"/><text x="5" y="25">${fmt(max,'',1)}</text><text x="5" y="175">0 ${esc(unit)}</text><polyline points="${points}"/>${series.map(b=>`<circle cx="${x(b)}" cy="${y(b)}" r="4" tabindex="0"><title>${esc(new Date(b.timestamp*1000).toISOString())}: ${fmt(b[field],` ${unit}`,4)}</title></circle>`).join('')}<text x="56" y="202">${esc(new Date(first*1000).toISOString().slice(5,16).replace('T',' '))} UTC</text><text text-anchor="end" x="740" y="202">${esc(new Date(last*1000).toISOString().slice(5,16).replace('T',' '))} UTC</text></svg><p class="hint">Only buckets with observations appear. Lines connect observations; they do not establish coverage between them.</p>`);
}
function groups(rows){if(!rows?.length)return empty();return `<div class="table-wrap"><table><thead><tr><th>Component / group</th><th>Observed events</th><th>Average (ms)</th><th>p95 (ms)</th><th>Errors</th></tr></thead><tbody>${rows.sort((a,b)=>b.count-a.count).map(r=>`<tr><td><code>${esc(r.name)}</code></td><td>${fmt(r.count)}</td><td>${fmt(r.average_ms)}</td><td>${fmt(r.p95_ms)}</td><td class="${r.errors?'bad':'good'}">${fmt(r.errors)}</td></tr>`).join('')}</tbody></table></div>`;}
function events(rows){if(!rows?.length)return empty();return `<input class="search" id="eventSearch" placeholder="Filter visible rows by route, status or component" aria-label="Search visible events"><div class="table-wrap"><table><thead><tr><th>Time</th><th>Method / component</th><th>Endpoint</th><th>Status</th><th>Duration</th><th>Trace / result</th></tr></thead><tbody id="eventRows">${rows.map(r=>`<tr ${r.trace_id?`data-trace="${esc(r.trace_id)}" tabindex="0" role="button" aria-label="Open trace"`:''}><td>${esc(when(r.timestamp))}</td><td><code>${esc(r.method||r.component)}</code></td><td><code>${esc(r.route)}</code></td><td class="${r.status==='error'||r.status==='timeout'?'bad':'good'}">${esc(r.status_code||r.status)}</td><td>${fmt(r.duration_ms,' ms')}</td><td><code>${esc(r.trace_id?.slice(0,12)||r.details?.error_type||r.status)}</code></td></tr>`).join('')}</tbody></table></div><p class="hint">Newest ${rows.length} observations shown. Select a correlated row to investigate.</p>`;}
function health(d){const s=d.summary;return `<div class="cards">${card('Observed requests / events',fmt(s.count),s.count?'Collected metadata in selected window':'No observations; health unknown')}${card('p95 response time',fmt(s.p95_ms,' ms'),'95% of observed timings were at or below this')}${card('Average response time',fmt(s.average_ms,' ms'),`p50 ${fmt(s.p50_ms,' ms')} · p99 ${fmt(s.p99_ms,' ms')}`)}${card('Observed error rate',fmt(s.error_rate==null?null:s.error_rate*100,'%'),`${fmt(s.errors)} errors · success ${fmt(s.success_rate==null?null:s.success_rate*100,'%')}`)}</div>`;}
function alerts(items){return items?.length?items.map(a=>`<article class="callout ${a.severity==='High'?'bad':'warn'}"><span class="badge">${esc(a.severity)}</span><h3>${esc(a.problem)} · <code>${esc(a.component)}</code></h3><p>${esc(a.impact)}</p><p class="hint">First ${esc(when(a.first_observed))} · Last ${esc(when(a.last_observed))} · ${a.occurrences} occurrences · ${esc(a.status)}</p><p>${esc(a.hypothesis)}</p><p><b>Next action:</b> ${esc(a.recommended_action)}</p><button data-trace="${esc(a.trace_id)}">Inspect evidence →</button>${detail('Underlying evidence',a.evidence)}</article>`).join(''):'<div class="callout">No threshold findings in the collected cohort. This does not prove the whole system is healthy.</div>';}
function render(snapshot){
 const d=snapshot.data,s=d.summary;let html='';
 $('notice').innerHTML=`<div class="callout ${snapshot.coverage.truncated?'warn':''}">${esc(snapshot.coverage.note)}${snapshot.coverage.truncated?'<b> Cohort limit reached: all displayed metrics describe only the most recent 20,000 matching events.</b>':''}</div>`;
 if(['overview','traffic','performance','slos'].includes(current)){
  html=health(d);
  if(current==='overview')html+=`<div class="cards">${card('Database probe',d.database?.probe||'Unavailable','Current SELECT 1 probe; not database availability')}${card('Pending jobs',fmt(d.queue?.counts?.pending??(d.queue?.counts?0:null)),'Current queue snapshot, separate from historical range')}${card('Failed / dead-letter jobs',fmt(d.queue?.counts?(d.queue.counts.failed||0)+(d.queue.counts.dead_letter||0):null),'Inspect queue history before retrying')}${card('Telemetry drops',fmt(d.collection?.dropped_events),'Current process since collector startup')}</div>`;
  html+=`<div class="panels">${chart(d.series,'count','Request traffic','requests',`Requests per ${d.bucket_minutes}-minute observed bucket.`)}${chart(d.series,'p95_ms','Request latency','ms','95th percentile by time bucket.')}</div>`;
  html+=panel('Latency and status distributions','Choose the metric to inspect its observed trend.',`<div class="chart-controls">${['average_ms','p50_ms','p95_ms','p99_ms','rps','client_errors','server_errors'].map(k=>`<button data-chart="${k}">${esc(k.replaceAll('_',' '))}</button>`).join('')}</div><div id="metricChart"></div>`);
  html+=panel('Needs Attention · Engineering insights','Findings are deduplicated per affected API in this time window. Causes remain hypotheses until investigated.',alerts(d.insights));
  if(current==='slos')html+=panel('Request success objective',d.slo.definition,`<div class="cards">${card('Configured target',fmt(d.slo.target*100,'%'),'Target, not achieved guarantee')}${card('Observed actual',fmt(d.slo.actual==null?null:d.slo.actual*100,'%'),'Collected HTTP responses below 400')}${card('Budget consumed',fmt(d.slo.budget_consumed_ratio==null?null:d.slo.budget_consumed_ratio*100,'%'),'Observed failure fraction / allowed failure fraction')}${card('Latency target',fmt(d.latency_target_ms,' ms'),'p95 objective')}</div>${detail('SLI definition and limitations',d.slo)}`);
  html+=panel('API performance','Grouped by actual route template; includes only observed requests.',groups(d.groups));
  if(current==='traffic')html+=`<div class="panels">${panel('HTTP methods','Observed request mix.',groups(d.by_method))}${panel('HTTP status codes','Failures include 4xx and 5xx.',groups(d.by_status))}</div>`;
  html+=panel('Recent requests','Select a request to inspect its correlated events.',events(d.recent));
 }else if(current==='architecture'){
  html=panel('Actual system flow',d.limitations,`<div class="flow"><b>Browser</b> → <b>FastAPI</b> → <b>Services</b> → <b>SQLAlchemy</b> → <b>Relational DB</b></div><div class="arch-nodes">${d.nodes.map(n=>`<details class="arch-node"><summary>${esc(n.name)}</summary><p>${esc(n.purpose)}</p><p class="hint">Ownership: ${esc(n.ownership)}</p><code>${esc(n.code)}</code><p class="hint">Monitoring: ${['api','database','ai','jobs','search'].includes(n.id)?'open corresponding section for actual observations':'component health unavailable'}</p>${['api','database','ai','jobs','search'].includes(n.id)?`<a href="#${n.id==='api'?'traffic':n.id}" class="good">View observations →</a>`:''}</details>`).join('')}</div>${d.edges.map(e=>`<div class="flow">${esc(e[0])} → ${esc(e[1])}</div>`).join('')}`);
 }else if(current==='decisions')html=panel('Architecture decision records','New decisions are explicitly dated. Existing architecture inferred from code is not a historical formal decision.',d.decisions.map(a=>`<details><summary>${esc(a.id)} · ${esc(a.title)} <span class="muted">${esc(a.status)}</span></summary>${json(a)}</details>`).join(''));
 else if(['configuration','infrastructure'].includes(current))html=panel('Telemetry collector','Ingestion failures and drops mean incomplete observations.',json(d.collection))+panel('Current process','Process-local values; unsupported infrastructure measurements are not synthesized.',json(d.process))+(d.configuration?panel('Safe configuration','Change environment variables and restart to configure. No secrets are exposed.',json(d.configuration)):'');
 else if(current==='jobs'){
  html=panel('Current durable queue','Current state is not filtered by the historical window.',d.queue?.counts?`<div class="cards">${Object.entries(d.queue.counts).map(([k,v])=>card(k,fmt(v),'Current persisted jobs')).join('')}</div>${detail('Queue coverage and limitations',d.queue.limitations)}${detail('Newest 100 job records (metadata only)',d.queue.jobs)}`:empty('Queue state unavailable.'));
  html+=panel('Job lifecycle evidence','Historical operations include enqueue, claim, completion, retry and recovery. Payloads are never shown.','<div id="jobHistory">Loading lifecycle events…</div>');
  loadJobHistory();
 }else{
  html=health(d);
  if(current==='ai')html+=`<div class="cards">${card('Reported + est. input tokens',fmt(d.usage.input_tokens),`${d.usage.provider_reported_input_tokens??0} provider · ${d.usage.estimated_input_tokens??0} estimated`)}${card('Reported + est. output tokens',fmt(d.usage.output_tokens),`${d.usage.provider_reported_output_tokens??0} provider · ${d.usage.estimated_output_tokens??0} estimated`)}${card('Cache hit rate',d.usage.cache_hit_rate==null?'Unavailable':`${fmt(d.usage.cache_hit_rate*100,'%')}`,`${d.usage.cache_hits??0} hits · ${d.usage.cache_misses??0} misses`)}${card('Estimated cost',d.usage.estimated_cost_usd==null?'Unavailable':`$${fmt(d.usage.estimated_cost_usd,'',6)}`,`${d.usage.priced_calls} priced · ${d.usage.quota_exceeded_count??0} quota fallbacks`)}${card('Latency p50 / p95 / p99',d.usage.p50_ms==null?'Unavailable':`${fmt(d.usage.p50_ms,'')} / ${fmt(d.usage.p95_ms,'')} / ${fmt(d.usage.p99_ms,' ms')}`,`${d.usage.budget_trimmed_tokens??0} tokens trimmed · ${d.usage.retries??0} retries`)}</div>${panel('Usage, quotas & token provenance','Distinguishes provider-reported tokens vs estimates and shows top features by frequency and cost.',json(d.usage))}<div class="panels">${panel('Models','Actual configured models called.',groups(d.by_model))}${panel('Features','AI operations grouped by actual feature name.',groups(d.by_feature))}</div>`;
  if(current==='database')html+=panel('Database health probe','Current lightweight query, migration revision and supported pool counters.',json(d.database))+panel('Transaction requests',d.transaction_scope,groups(d.transactions));
  if(current==='search')html+=panel('Search results',d.limitations,card('Observed empty-result rate',fmt(d.empty_result_rate==null?null:d.empty_result_rate*100,'%'),'Successful search operations with result counts'));
  if(d.limitations)html+=panel('Coverage limitations','Capabilities not measured here are explicitly unavailable.',json(d.limitations));
  html+=chart(d.series,'count','Operational events over time','events','Only recorded observations in the selected window.');
  html+=panel('Component breakdown','Observed operations only.',groups(d.groups));
  html+=panel('Recent evidence','Select a correlated event to inspect its trace.',events(d.recent));
 }
 $('content').innerHTML=html;
 bindEvents();
}
async function loadJobHistory(){try{const p=params();p.set('kind','operation');p.set('limit','200');const data=await get('/api/engineering/events?'+p);if(current==='jobs'&&$('jobHistory'))$('jobHistory').innerHTML=events(data.events.filter(event=>event.component.startsWith('jobs.')))+detail('Coverage', {scope:'Job lifecycle events within newest 200 operation records',next_offset:data.next_offset});bindEvents();}catch(e){if($('jobHistory'))$('jobHistory').textContent=e.message;}}
function bindEvents(){const search=$('eventSearch');if(search)search.oninput=()=>{for(const row of $('eventRows').rows)row.hidden=!row.textContent.toLowerCase().includes(search.value.toLowerCase());};}
async function openTrace(id){
 if(!/^[a-f0-9]{32}$/.test(id||''))return;
 $('traceContent').innerHTML=empty('Loading correlated evidence…');if(!$('traceDialog').open)$('traceDialog').showModal();
 try{const p=params();p.set('trace_id',id);p.set('limit','200');p.delete('route');p.delete('method');p.delete('status_code');const data=await get('/api/engineering/events?'+p);const rows=data.events.sort((a,b)=>a.timestamp-b.timestamp),root=rows.find(r=>r.kind==='http'),max=Math.max(...rows.map(r=>r.duration_ms||0),1);$('traceContent').innerHTML=`<p class="hint">Trace <code>${esc(id)}</code>. Root duration includes the full HTTP response. Internal spans may overlap and are sampled; do not sum them as exclusive time.</p>${root?`<h3>${esc(root.method)} ${esc(root.route)} · ${fmt(root.duration_ms,' ms')}</h3>`:''}${!rows.some(r=>r.kind==='span')?'<div class="callout">No internal spans recorded for this trace. It may be unsampled.</div>':''}${rows.map(r=>`<details><summary><b>${esc(r.component)}</b> · ${fmt(r.duration_ms,' ms')} · ${esc(r.status)} · ${esc(r.details.error_type||r.details.sql_operation||r.kind)}</summary><div class="span-track"><i style="width:${Math.max(1,(r.duration_ms||0)/max*100)}%"></i></div>${json(r)}</details>`).join('')||empty()}${data.next_offset!==null?'<p class="warn">Trace exceeds 200 events; inspect the paginated events API for remaining evidence.</p>':''}`;}catch(e){$('traceContent').textContent=e.message;}
}
async function apiExplorer(){
 catalogueData=await get('/api/engineering/catalogue');
 const stats=await get('/api/engineering/snapshot/traffic?'+params());last=stats;
 $('notice').innerHTML='<div class="callout">Read-only API catalogue. Examples are schema-derived and validated where provided; never captured private traffic. Existing undeclared contracts are flagged.</div>';
 $('routes').innerHTML=[...new Set(catalogueData.routes.map(r=>r.path))].map(p=>`<option value="${esc(p)}">`).join('');
 $('content').innerHTML=panel('Actual HTTP route inventory',`${catalogueData.routes.length} discovered route methods. Search route, method, module, purpose or direct code calls.`, '<input id="apiSearch" class="search" aria-label="Search API catalogue" placeholder="Search endpoint, feature or service…"><div id="apiList"></div>');
 function paint(){const q=$('apiSearch').value.toLowerCase();$('apiList').innerHTML=catalogueData.routes.filter(r=>JSON.stringify(r).toLowerCase().includes(q)).map(r=>{const observed=stats.data.groups.find(g=>g.name===r.path);return `<details><summary class="api-summary"><code>${esc(r.method)} ${esc(r.path)}</code><span class="muted">${esc(r.module)} · ${observed?`${observed.count} requests (all methods)`:'No observations'}</span></summary><p>${esc(r.purpose)}</p><p class="hint">${esc(r.authentication)} · ${esc(r.authorization)}</p><code>${esc(r.source)}</code>${r.documentation_gap?`<p class="warn">${esc(r.documentation_gap)} — no guaranteed success response example.</p>`:''}${detail('Request: path/query/header parameters, validation and body schema',r.contract.parameters||[])}${detail('Request body contract',r.contract.requestBody||'No declared body')}${detail('Schema-derived request example',r.request_example||'No validated example available; use the actual schema')}${detail('Declared responses and error contracts',r.contract.responses||'Route omitted from OpenAPI')}${detail('Schema-derived response example',r.response_example||'No validated response example available')}${detail('Application flow: actual direct code calls',r.direct_code_calls)}<p class="hint">${esc(r.database_interactions)}</p>${detail('Rate-limit dependencies (source references)',r.rate_limits)}${detail('Observed performance (all methods for this route)',observed||'No observations')}<button data-api-route="${esc(r.path)}">Inspect requests and traces →</button>${detail('Full actual OpenAPI operation',r.contract)}</details>`;}).join('')||empty('No API matches this search.');}
 $('apiSearch').oninput=paint;paint();$('content').insertAdjacentHTML('beforeend',panel('Shared API schemas','Actual OpenAPI components, including request/response fields, constraints and references.',detail('Expand all schema definitions',catalogueData.schemas)));
}
async function refresh(){
 if(busy)return;busy=true;const generation=requestGeneration,section=current;
 $('refresh').disabled=true;
 try{if(current==='apis')await apiExplorer();else{const data=await get(`/api/engineering/snapshot/${current}?`+params());if(generation!==requestGeneration)return;last=data;render(data);}$('updated').textContent=`Updated ${new Date().toLocaleTimeString()} · ${live?'Live polling every 10s':'Paused'} · ${section}`;}
 catch(e){if(generation===requestGeneration){$('notice').textContent=e.message;$('content').innerHTML=empty('No monitoring data is being displayed.');}}
 finally{busy=false;$('refresh').disabled=false;if(generation!==requestGeneration)refresh();}
}
function navigate(){const key=location.hash.slice(1),s=sections.find(s=>s[0]===key)||sections[0];current=s[0];requestGeneration++;$('title').textContent=s[2];$('subtitle').textContent=s[3];$('crumb').textContent=s[1].toUpperCase();document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('active',a.dataset.section===current));refresh();}
$('refresh').onclick=refresh;$('live').onclick=()=>{live=!live;$('live').textContent=live?'● Live':'Ⅱ Paused';$('live').setAttribute('aria-pressed',String(live));if(live)refresh();};
$('hours').onchange=()=>{document.querySelectorAll('.custom').forEach(e=>e.hidden=$('hours').value!=='custom');if($('hours').value==='custom'){live=false;$('live').textContent='Ⅱ Paused';$('live').setAttribute('aria-pressed','false');}else refresh();};
for(const id of ['bucket','method','status'])$(id).onchange=refresh;
$('closeTrace').onclick=()=>$('traceDialog').close();
document.addEventListener('click',e=>{const trace=e.target.closest('[data-trace]');if(trace){openTrace(trace.dataset.trace);return;}const metric=e.target.closest('[data-chart]');if(metric&&last){const k=metric.dataset.chart;$('metricChart').innerHTML=chart(last.data.series,k,k.replaceAll('_',' '),k.endsWith('_ms')?'ms':k==='rps'?'requests/s':'errors','Observed buckets only.');}const api=e.target.closest('[data-api-route]');if(api){$('route').value=api.dataset.apiRoute;location.hash='#traffic';}});
document.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.matches('tr[data-trace]'))openTrace(e.target.dataset.trace);});
window.addEventListener('hashchange',navigate);setInterval(()=>{if(live&&!document.hidden&&!$('traceDialog').open&&current!=='apis')refresh();},10000);navigate();
