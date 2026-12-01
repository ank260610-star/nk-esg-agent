import {RequestError, decodeResponse, runStatus, revisionFrom, buildMetricReview} from './business-client.js?v=optional-review-1';

const root=()=>document.getElementById('business-root');
const feedback=document.getElementById('feedback');
const drafts=new Map(), keys=new Map(), controllers=new Set();
let pending=false, stale=false, generation=0, timer=null, pollDelay=2000, pollingRun=null;
let lastFocus=null, pdfController=null;
let unresolved=null;
let sidebarCollapsed=null;
const retryButton=document.createElement('button');retryButton.type='button';retryButton.hidden=true;retryButton.textContent='核对原请求结果（同键重试）';feedback.after(retryButton);
function syncEditors(){
  root().querySelectorAll('form[data-operation="metric"]').forEach(f=>{f.querySelector('[data-correction]').hidden=f.elements.action.value!=='correct';});
  root().querySelectorAll('form[data-operation="disposition"]').forEach(f=>{
    const resolving=f.elements.decision.value==='resolve';
    const fields=f.querySelector('[data-resolution]');if(fields)fields.hidden=!resolving;
    const evidence=f.querySelector('[name="resolution_evidence_ids"]');if(evidence)evidence.disabled=!resolving;
  });
}
function notify(message,error=false) {feedback.textContent=message;feedback.classList.toggle('error',error);feedback.hidden=false;}
function saveDrafts() {
  root().querySelectorAll('form[data-draft]').forEach(form=>{
    const fields={};form.querySelectorAll('textarea,select').forEach(n=>{fields[n.name]=n.multiple?[...n.selectedOptions].map(o=>o.value):n.value;});
    drafts.set(form.dataset.draft,fields);
  });
}
function restoreDrafts() {
  root().querySelectorAll('form[data-draft]').forEach(form=>{
    const fields=drafts.get(form.dataset.draft);if(!fields)return;
    form.querySelectorAll('textarea,select').forEach(n=>{if(Object.hasOwn(fields,n.name)){if(n.multiple){[...n.options].forEach(o=>{o.selected=fields[n.name].includes(o.value);});}else n.value=fields[n.name];}});
  });
  syncEditors();
}
function disableWrites() {root().querySelectorAll('form[data-operation] button[type=submit]').forEach(n=>{n.disabled=true;});}
function syncSidebar() {
  const workspace=root().querySelector('.workspace'),sidebar=root().querySelector('.sidebar');
  if(!workspace||!sidebar)return;
  if(sidebarCollapsed===null){
    const narrow=window.matchMedia?.('(max-width:700px)').matches??false;
    try{
      const saved=window.sessionStorage?.getItem('esg-sidebar-collapsed');
      sidebarCollapsed=saved==='true'||(saved!=='false'&&narrow);
    }catch{sidebarCollapsed=narrow;}
  }
  try{window.sessionStorage?.setItem('esg-sidebar-collapsed',String(sidebarCollapsed));}catch{}
  workspace.dataset.sidebarCollapsed=String(sidebarCollapsed);
  sidebar.dataset.collapsed=String(sidebarCollapsed);
  sidebar.querySelector('#sidebar-content').hidden=sidebarCollapsed;
  const toggle=sidebar.querySelector('[data-sidebar-toggle]');
  toggle.hidden=false;toggle.setAttribute('aria-expanded',String(!sidebarCollapsed));
  const label=sidebarCollapsed?'展开报告侧栏':'收起报告侧栏';
  toggle.setAttribute('aria-label',label);toggle.title=label;
}
function initTabs(selected='metrics') {
  const tabs=[...root().querySelectorAll('[role=tab]')];
  if(!tabs.length)return;
  tabs.forEach(t=>{const active=t.dataset.panel===selected;t.setAttribute('aria-selected',String(active));t.tabIndex=active?0:-1;});
  root().querySelectorAll('[role=tabpanel]').forEach(p=>{p.hidden=p.id!==selected;});
  root().querySelectorAll('[data-nav-panel]').forEach(button=>{
    const active=button.dataset.navPanel===selected;
    button.classList.toggle('is-active',active);button.setAttribute('aria-pressed',String(active));
  });
}
function sameTaskURL(task) {
  const url=new URL('/',location.origin);url.searchParams.set('task_id',task);
  if(root().dataset.comparisonSelected==='true'){
    url.searchParams.set('compare_selection','1');
    const ids=JSON.parse(root().dataset.comparisonTasks||'[]');
    if(Array.isArray(ids))ids.forEach(id=>url.searchParams.append('compare_task',id));
  }
  return url;
}
async function request(url,options={}) {
  const controller=new AbortController();controllers.add(controller);
  const timeout=setTimeout(()=>controller.abort(),20000);
  try {
    const response=await fetch(url,{...options,credentials:'same-origin',signal:controller.signal,redirect:'error',headers:{Accept:'application/json',...options.headers}});
    if(!response.headers.get('content-type')?.includes('application/json'))throw new RequestError('服务器未返回预期数据；请刷新核对实际提交结果。','INVALID_RESPONSE',true);
    const payload=await response.json();return {data:decodeResponse(response.status,payload),payload};
  }catch(error){
    if(error instanceof RequestError)throw error;
    throw new RequestError('连接中断或超时，提交是否生效尚未确定。请先刷新核对，不要重复操作。','NETWORK_ERROR',true);
  }finally{clearTimeout(timeout);controllers.delete(controller);}
}
async function refresh({preserve=true, expected=null}={}) {
  if(!root().dataset.taskId)return;
  const task=root().dataset.taskId,version=Number(root().dataset.revision),epoch=++generation;
  const selected=root().querySelector('[role=tab][aria-selected=true]')?.dataset.panel;
  if(preserve)saveDrafts();
  const controller=new AbortController();controllers.add(controller);const timeout=setTimeout(()=>controller.abort(),20000);
  try{
    const response=await fetch(sameTaskURL(task),{credentials:'same-origin',cache:'no-store',signal:controller.signal,redirect:'error'});
    if(!response.ok||!response.headers.get('content-type')?.includes('text/html'))throw new Error('读取失败');
    const parsed=new DOMParser().parseFromString(await response.text(),'text/html');
    const next=parsed.getElementById('business-root'),revision=Number(next?.dataset.revision);
    if(!next||next.dataset.taskId!==task||!Number.isSafeInteger(revision)||revision<version||(expected!==null&&revision<expected))throw new Error('快照不一致');
    if(epoch!==generation||root().dataset.taskId!==task)return false;
    root().replaceWith(document.importNode(next,true));initTabs(selected);syncSidebar();if(preserve)restoreDrafts();syncEditors();stale=false;
    if(unresolved)disableWrites();
    return true;
  }catch(error){stale=true;disableWrites();throw new RequestError('无法取得当前任务快照。草稿已保留，请点击“刷新任务”重试；不回退到演示数据。','SNAPSHOT_UNAVAILABLE');}
  finally{clearTimeout(timeout);controllers.delete(controller);}
}
function clearPoll(){clearTimeout(timer);timer=null;}
function renderRun(data) {
  const status=runStatus(data.status,data.cancel_requested);
  const target=root().querySelector('.run-card .status');if(target)target.textContent=status.label;
  const button=root().querySelector('[data-run-cancel]');
  if(button){button.hidden=!status.active;button.disabled=Boolean(data.cancel_requested);button.textContent=data.cancel_requested?'正在停止…':'取消本轮运行';}
  const note=root().querySelector('[data-run-note]');
  if(note&&data.cancel_requested)note.textContent='已收到取消请求，正在停止运行；停止完成前不会启动新运行。';
  const progress=data.progress;
  if(progress&&Number.isSafeInteger(progress.completed)&&Number.isSafeInteger(progress.total)){
    const bar=root().querySelector('[data-run-progress]');if(bar){bar.max=progress.total;bar.value=progress.completed;}
    const label=root().querySelector('[data-run-progress-label]');if(label)label.textContent=`已保存处理步骤 ${progress.completed}/${progress.total}`;
    const steps=root().querySelector('[data-run-steps]');
    if(steps&&Array.isArray(progress.steps)){
      steps.replaceChildren(...progress.steps.map(step=>{const li=document.createElement('li');li.textContent=`${step.label}：${step.done}/${step.total}${step.complete?' · 已保存':''}`;return li;}));
    }
    const last=root().querySelector('[data-run-last-action]');if(last)last.textContent=progress.last_action?`最近完成工具：${progress.last_action}`:'';
  }
  return status;
}
let cancelling=false;
document.addEventListener('click',async event=>{
  const button=event.target.closest('[data-run-cancel]');if(!button||cancelling||button.disabled)return;
  const task=root().dataset.taskId,runId=button.dataset.runId;
  cancelling=true;button.disabled=true;
  try{
    const {data}=await request(`/tasks/${encodeURIComponent(task)}/agent-runs/${encodeURIComponent(runId)}/cancel`,{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    if(root().dataset.taskId!==task)return;
    const status=renderRun(data);
    notify(status.active?'取消请求已受理，正在等待运行退出；已保存结果与费用记录保留。':`${status.label}，请核对当前结果。`);
    if(status.active){clearPoll();timer=setTimeout(()=>poll(runId,task,generation),500);}else{await refresh();}
  }catch(error){
    notify(`取消结果尚未确认。${error.message} 请刷新查询运行状态。`,true);
    if(root().dataset.taskId===task){clearPoll();timer=setTimeout(()=>poll(runId,task,generation),500);}
  }finally{cancelling=false;}
});
async function poll(runId, task, epoch) {
  clearPoll();if(epoch!==generation||root().dataset.taskId!==task)return;
  try{
    const {data}=await request(`/tasks/${encodeURIComponent(task)}/agent-runs/${encodeURIComponent(runId)}`);
    if(epoch!==generation||root().dataset.taskId!==task)return;
    const status=renderRun(data);
    if(status.active){pollDelay=Math.min(pollDelay*1.3,8000);timer=setTimeout(()=>poll(runId,task,epoch),pollDelay);return;}
    pollingRun=null;const ok=await refresh();if(ok)notify(data.status==='waiting_review'?'分析已暂停，已有结果可直接查看或导出；核对与修正按需展开。':data.status==='failed'?`运行失败：${data.error || '未提供原因'}`:`${status.label}，已刷新当前任务结果。`,data.status==='failed');
  }catch(error){if(root().dataset.taskId===task&&(epoch===generation||error.code==='SNAPSHOT_UNAVAILABLE')){pollingRun=null;notify(`${error.message} 已停止轮询，请刷新任务后再查询。`,true);}}
}
function startPolling() {
  clearPoll();const workspace=root().querySelector('.workspace');
  if(!workspace||!['queued','running'].includes(workspace.dataset.runStatus))return;
  pollingRun=workspace.dataset.runId;pollDelay=2000;
  const task=root().dataset.taskId,epoch=generation;
  timer=setTimeout(()=>poll(pollingRun,task,epoch),pollDelay);
}
// Events are delegated because SSR replaces the root.
document.addEventListener('input',event=>{if(event.target.closest('form[data-draft]'))saveDrafts();});
document.addEventListener('change',event=>{if(event.target.closest('form[data-draft]')){saveDrafts();syncEditors();}});
document.addEventListener('submit',async event=>{
  const form=event.target.closest('form[data-operation]');if(!form)return;event.preventDefault();
  if(pending||stale||unresolved){notify(unresolved?'上次写入结果尚未确定，请先核对原请求结果。':'请先刷新当前任务状态，再核对并提交。',true);return;}
  const fields=new FormData(form);let body=Object.fromEntries(fields);body.expected_revision=Number(body.expected_revision);
  if(body.resolution_evidence_ids!==undefined)body.resolution_evidence_ids=body.resolution_evidence_ids.split(/[\s,，]+/).filter(Boolean);
  if(form.dataset.operation==='metric'){
    body.evidence_ids=fields.getAll('evidence_ids').join(' ');
    try{body=buildMetricReview(body);}catch(error){notify(error.message,true);return;}
  }
  if(body.reason!==undefined&&!body.reason.trim()){notify('请填写复核理由。',true);return;}
  if(body.question!==undefined&&!body.question.trim()){notify('请输入问题。',true);return;}
  if(body.message!==undefined&&!body.message.trim()){notify('请输入明确的目标编号，例如：选择目标1。',true);return;}
  const writeButtons=[...root().querySelectorAll('form[data-operation] button[type=submit]')].map(button=>({button,disabled:button.disabled}));
  saveDrafts();pending=true;clearPoll();disableWrites();
  const operation=form.dataset.operation,draft=form.dataset.draft,task=root().dataset.taskId;
  let confirmed=false;
  try{
    const headers={'Content-Type':'application/json'};
    if(['export','metric','target'].includes(operation)){const fingerprint=JSON.stringify(body);if(keys.get(draft)?.body!==fingerprint)keys.set(draft,{id:crypto.randomUUID(),body:fingerprint});headers['Idempotency-Key']=keys.get(draft).id;}
    const {data,payload}=await request(form.getAttribute('action'),{method:'POST',headers,body:JSON.stringify(body)});
    if(operation==='run'){
      if(typeof data.run_id!=='string')throw new RequestError('未取得运行ID，请刷新核对。','INVALID_RESPONSE',true);
      confirmed=true;drafts.delete(draft);
      const loaded=await refresh({preserve:false});restoreDrafts();
      if(loaded){notify('请求已受理，正在查询运行状态；受理不等于完成。');pollDelay=2000;pollingRun=data.run_id;timer=setTimeout(()=>poll(data.run_id,task,generation),pollDelay);}
    }else{
      const revision=revisionFrom(data,payload);confirmed=true;keys.delete(draft);drafts.delete(draft);
      const loaded=await refresh({preserve:false,expected:revision});restoreDrafts();
      if(loaded&&['metric','review','disposition','target'].includes(operation)){const guide=root().querySelector('.next-step-card');if(guide){guide.open=true;guide.scrollIntoView({block:'start',behavior:window.matchMedia?.('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'});}}
      if(loaded)notify(operation==='target'?'核心碳目标已保存；T01—T04仍需逐项核查，旧导出已标记过期。':operation==='metric'?'指标复核已保存，已刷新记录、检查和旧导出的过期状态。':['review','disposition'].includes(operation)?`人工核查已保存，当前revision ${root().dataset.revision}，已刷新评分和导出状态。`:'服务端导出已生成，请在右侧下载。');
    }
  }catch(error){
    if(['metric','target'].includes(operation)&&error.uncertain&&!confirmed){unresolved={task,draft,url:form.getAttribute('action'),body:JSON.stringify(body),key:keys.get(draft).id};retryButton.hidden=false;}
    if(!error.uncertain)keys.delete(draft);
    if(error.code==='REVISION_CONFLICT'||error.code==='RUN_BUSY'||error.uncertain){stale=true;}
    notify(confirmed?`服务端已受理，但页面刷新未完成。请刷新核对，勿重复提交。${error.message}`:error.message,true);
  }finally{
    pending=false;
    if(stale||unresolved){disableWrites();notify(`${feedback.textContent} ${unresolved?'请点击“核对原请求结果（同键重试）”，保留当前页面。':'点击“刷新任务”核对后再操作。'}`,true);}
    if(!stale&&!unresolved&&!confirmed){for(const {button,disabled} of writeButtons)button.disabled=disabled;}
    // A definite validation rejection leaves the existing form editable; ambiguous outcomes remain blocked.
  }
});
retryButton.addEventListener('click',async()=>{
  if(pending||!unresolved||root().dataset.taskId!==unresolved.task)return;
  pending=true;retryButton.disabled=true;const saved=unresolved;
  try{
    const {data,payload}=await request(saved.url,{method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':saved.key},body:saved.body});
    const revision=revisionFrom(data,payload);unresolved=null;retryButton.hidden=true;keys.delete(saved.draft);drafts.delete(saved.draft);
    await refresh({preserve:false,expected:revision});restoreDrafts();notify('原请求已核对为成功，已刷新当前结果。');
  }catch(error){
    if(!error.uncertain){unresolved=null;retryButton.hidden=true;keys.delete(saved.draft);stale=true;}
    notify(`${error.message} 草稿已保留；${unresolved?'可再次核对原请求结果。':'请刷新任务后核对。'}`,true);
  }finally{pending=false;retryButton.disabled=false;}
});
document.addEventListener('click',async event=>{
  if(event.target.closest('[data-sidebar-toggle]')){
    sidebarCollapsed=!sidebarCollapsed;syncSidebar();return;
  }
  const next=event.target.closest('[data-review-next]');
  if(next){
    const target=document.getElementById(next.dataset.reviewTarget);
    if(!target||!root().contains(target)){notify('这条待办已变化，请刷新任务后重新定位。',true);return;}
    if(next.dataset.reviewPanel)initTabs(next.dataset.reviewPanel);
    for(let node=target;node&&node!==root();node=node.parentElement){if(node.tagName==='DETAILS')node.open=true;}
    const focus=target.tagName==='DETAILS'?target.querySelector('summary'):target;
    if(focus){if(!focus.hasAttribute('tabindex'))focus.setAttribute('tabindex','-1');focus.focus({preventScroll:true});}
    target.scrollIntoView({block:'center',behavior:window.matchMedia?.('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'});
    return;
  }
  const navigation=event.target.closest('[data-nav-panel]');
  if(navigation){
    initTabs(navigation.dataset.navPanel);
    if(window.matchMedia?.('(max-width:700px)').matches){
      sidebarCollapsed=true;syncSidebar();
    }
    const panel=document.getElementById(navigation.dataset.navPanel);
    if(panel&&root().contains(panel)&&panel.getAttribute('role')==='tabpanel'){
      if(!panel.hasAttribute('tabindex'))panel.setAttribute('tabindex','-1');
      panel.focus({preventScroll:true});
      panel.scrollIntoView({block:'start',behavior:window.matchMedia?.('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'});
    }
    return;
  }
  const refreshButton=event.target.closest('[data-refresh]');
  if(refreshButton){
    if(pending)return;refreshButton.disabled=true;clearPoll();
    try{if(await refresh()){notify('已取得当前版本；未提交草稿已保留，请核对后决定是否提交。');startPolling();}}catch(error){notify(error.message,true);}finally{document.querySelectorAll('[data-refresh]').forEach(b=>{b.disabled=false;});}return;
  }
  const artifact=event.target.closest('[data-artifact]');if(artifact){event.preventDefault();await downloadArtifact(artifact);return;}
  if(event.target.closest('[data-audit]')){await loadAudit();return;}
  const tab=event.target.closest('[role=tab][data-panel]');if(tab){initTabs(tab.dataset.panel);return;}
  const evidence=event.target.closest('a[data-evidence]');if(evidence){event.preventDefault();await openEvidence(evidence);}
});
document.addEventListener('keydown',event=>{
  const current=event.target.closest('[role=tab][data-panel]');if(!current)return;
  const tabs=[...root().querySelectorAll('[role=tab]')],index=tabs.indexOf(current);
  const next=event.key==='ArrowRight'?(index+1)%tabs.length:event.key==='ArrowLeft'?(index+tabs.length-1)%tabs.length:event.key==='Home'?0:event.key==='End'?tabs.length-1:null;
  if(next!==null){event.preventDefault();initTabs(tabs[next].dataset.panel);tabs[next].focus();}
});
async function openEvidence(link) {
  const source=document.getElementById(`ev-${link.dataset.evidence}`);if(!source){notify('证据详情缺失，请刷新任务。',true);return;}
  const href=source.dataset.viewer;
  if(!/^\/api\/reports\/[A-Za-z0-9_.:%-]+\/pdf#page=[1-9]\d*$/.test(href)){notify('证据查看链接无效。',true);return;}
  lastFocus=link;document.getElementById('evidence-heading').textContent=source.querySelector('h4').textContent;
  document.getElementById('evidence-meta').textContent=source.querySelector('.source-meta').textContent;
  document.getElementById('evidence-text').textContent=source.querySelector('pre').textContent;
  const dialog=document.getElementById('evidence-dialog'),frame=document.getElementById('pdf-frame'),status=document.getElementById('pdf-status'),external=document.getElementById('pdf-link');
  frame.hidden=true;frame.removeAttribute('src');external.href=href;external.hidden=true;status.textContent='正在检查登记PDF…';dialog.showModal();
  pdfController?.abort();const controller=new AbortController();pdfController=controller;
  const timeout=setTimeout(()=>controller.abort(),15000);
  try{
    const response=await fetch(href,{credentials:'same-origin',headers:{Range:'bytes=0-4'},signal:controller.signal});
    if(!response.ok||!response.headers.get('content-type')?.includes('application/pdf'))throw new Error(response.status===403||response.status===401?'无权访问登记PDF。':'登记PDF不存在或当前不可用。');
    if(pdfController!==controller||!dialog.open)return;
    frame.src=href;frame.hidden=false;external.hidden=false;status.textContent='请核对原文；若内嵌查看器不可用，可在新窗口打开。';
  }catch(error){if(pdfController===controller&&dialog.open)status.textContent=error.name==='AbortError'?'PDF读取超时，请关闭后重试。':error.message;}
  finally{clearTimeout(timeout);controller.abort();}
}
const dialog=document.getElementById('evidence-dialog');
document.getElementById('close-evidence').addEventListener('click',()=>dialog.close());
dialog.addEventListener('close',()=>{pdfController?.abort();pdfController=null;document.getElementById('pdf-frame').removeAttribute('src');lastFocus?.focus();});
window.addEventListener('pagehide',()=>{generation++;clearPoll();controllers.forEach(c=>c.abort());pdfController?.abort();});
initTabs(root().dataset.initialPanel||'metrics');syncSidebar();syncEditors();startPolling();

async function loadAudit(){
  const target=root().querySelector('[data-audit-events]');target.textContent='正在读取复核历史…';
  const task=root().dataset.taskId,epoch=generation;
  try{
    const {data}=await request(`/tasks/${encodeURIComponent(task)}/metric-reviews`);
    if(epoch!==generation||root().dataset.taskId!==task)return;
    target.replaceChildren();
    for(const ev of data.events||[]){
      const item=document.createElement('details'),title=document.createElement('summary');
      title.textContent=`${ev.action==='correct'?'人工修正':'确认'} · ${ev.actor} · ${ev.at} · 版本 ${ev.revision}`;
      const reason=document.createElement('p');reason.textContent=`理由：${ev.reason}`;
      const evidence=document.createElement('p');evidence.textContent=`证据：${(ev.evidence_ids||[]).join('、')}`;
      const table=document.createElement('table');table.className='audit-diff';
      const heading=document.createElement('tr');for(const label of ['字段','复核前','复核后']){const th=document.createElement('th');th.textContent=label;heading.append(th);}table.append(heading);
      const labels={record_id:'记录标识',raw_value:'原文值',value:'标准值',raw_unit:'原文单位',canonical_unit:'标准单位',status:'提取状态',review_state:'复核状态',origin:'来源',supersedes_id:'替代的旧记录',revision:'版本',is_current:'当前有效',boundary_text:'范围边界',boundary_key:'边界标识',method_text:'核算方法',denominator:'分母口径',conversion_rule:'换算说明',extraction_note:'提取说明'};
      for(const [field,label] of Object.entries(labels)){
        const row=document.createElement('tr');
        for(const value of [label,ev.before?.[field],ev.after?.[field]]){const cell=document.createElement('td');cell.textContent=value===null?'未提供':value===undefined?'未记录':value===''?'空字符串':typeof value==='object'?Object.values(value).filter(v=>v!==null).join(' · '):String(value);row.append(cell);}
        table.append(row);
      }
      item.append(title,reason,evidence,table);target.append(item);
    }
    if(!target.childNodes.length)target.textContent='暂无指标复核历史。';
  }catch(error){target.textContent=error.message;}
}

async function downloadArtifact(link) {
  if(link.disabled)return;link.disabled=true;
  const controller=new AbortController();controllers.add(controller);const timeout=setTimeout(()=>controller.abort(),20000);
  try {
    const response=await fetch(link.dataset.url,{credentials:'same-origin',signal:controller.signal,redirect:'error'});
    if(!response.ok){
      const message={401:'用户会话已失效，请重新打开任务。',403:'无权下载此产物。',404:'产物不存在或不属于当前用户。'}[response.status] || '服务端下载失败。';
      throw new Error(message);
    }
    const revision=response.headers.get('X-Artifact-Revision'),current=response.headers.get('X-Artifact-Current');
    if(revision===null||!['true','false'].includes(current))throw new Error('下载响应缺少版本信息，请刷新后重试。');
    const anchor=document.createElement('a');
    anchor.href=link.dataset.url;anchor.download=link.dataset.filename||'analysis-result';document.body.append(anchor);anchor.click();anchor.remove();
    notify(`已发起服务端文件下载 · revision ${revision}${current==='false'?' · 已过期，仅供历史核对':''}`);
  }catch(error){notify(error.name==='AbortError'?'下载超时，请重试。':error.message,true);}
  finally{clearTimeout(timeout);controllers.delete(controller);link.disabled=false;}
}
