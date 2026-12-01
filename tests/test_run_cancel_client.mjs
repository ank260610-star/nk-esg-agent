import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import * as client from '../backend/src/esg_app/static/js/business-client.js';

for(const fail of [false,true])test(`cancel ${fail?'uncertain failure':'acknowledgement'} keeps stopping distinct from cancelled`,async()=>{
  const handlers={},timers=[],calls=[];
  const button={disabled:false,hidden:false,textContent:'取消本轮运行',dataset:{runId:'r'}};
  const status={textContent:'运行中'},note={textContent:''};
  const root={dataset:{taskId:'t'},querySelector:s=>s==='[data-run-cancel]'?button:s==='.run-card .status'?status:s==='[data-run-note]'?note:null,querySelectorAll:()=>[]};
  const node=()=>({hidden:false,textContent:'',after(){},addEventListener(){},classList:{toggle(){}}});
  const feedback=node(),dialog=node();
  const document={getElementById:id=>id==='business-root'?root:id==='feedback'?feedback:dialog,createElement:node,
    addEventListener:(type,fn)=>{(handlers[type]??=[]).push(fn);}};
  const context={...client,document,AbortController,crypto:{randomUUID:()=> 'key'},window:{addEventListener(){}},
    setTimeout:(fn,delay)=>{timers.push({fn,delay});return timers.length;},clearTimeout(){},
    fetch:async(url,options)=>{calls.push({url,options});if(fail)throw new Error('offline');
      return {status:200,headers:{get:()=> 'application/json'},json:async()=>({ok:true,data:{status:'running',cancel_requested:true,run_id:'r'}})};}};
  vm.runInNewContext(fs.readFileSync('backend/src/esg_app/static/js/business.js','utf8').replace(/^import .*?;\n/,''),context);
  // Only invoke the cancellation handler: later click handlers target unrelated controls.
  await handlers.click[0]({target:{closest:()=>button}});
  assert.equal(calls[0].url,'/tasks/t/agent-runs/r/cancel');
  assert.equal(calls[0].options.body,'{}');
  assert.equal(button.disabled,true);
  assert.notEqual(status.textContent,'已取消');
  assert.match(feedback.textContent,fail?/尚未确认/:/等待运行退出/);
  assert.ok(timers.some(t=>t.delay===500));
});
