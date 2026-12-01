import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import * as client from '../backend/src/esg_app/static/js/business-client.js';

for(const panel of ['metrics','questions',''])test(`next action reveals ${panel||'check'} target without submitting`,()=>{
  const handlers={},fetches=[];
  const group={tagName:'DETAILS',open:false,parentElement:null};
  const detail={tagName:'DETAILS',open:false,parentElement:group,scrollIntoView(){this.scrolled=true;},querySelector:()=>focus};
  const focus={focus(){this.focused=true;},hasAttribute:()=>false,setAttribute(){}};
  const target=panel?detail:{...focus,tagName:'SUMMARY',parentElement:detail,scrollIntoView(){this.scrolled=true;}};
  const next={dataset:{reviewTarget:'target',reviewPanel:panel}};
  const tabs=['metrics','questions'].map(name=>({dataset:{panel:name},setAttribute(key,value){this[key]=value;}}));
  const panels=['metrics','questions'].map(id=>({id,hidden:id!=='metrics'}));
  const root={dataset:{},contains:node=>node===target,querySelector:()=>null,
    querySelectorAll:s=>s==='[role=tab]'?tabs:s==='[role=tabpanel]'?panels:[]};group.parentElement=root;
  const node=()=>({after(){},addEventListener(){},classList:{toggle(){}}});
  const feedback=node(),dialog=node();
  const document={getElementById:id=>id==='business-root'?root:id==='feedback'?feedback:id==='target'?target:dialog,
    createElement:node,addEventListener:(type,fn)=>{(handlers[type]??=[]).push(fn);}};
  const context={...client,document,AbortController,window:{addEventListener(){},matchMedia:()=>({matches:true})},
    setTimeout,clearTimeout,fetch:()=>{fetches.push(1);}};
  vm.runInNewContext(fs.readFileSync('backend/src/esg_app/static/js/business.js','utf8').replace(/^import .*?;\n/,''),context);
  handlers.click[1]({target:{closest:selector=>selector==='[data-review-next]'?next:null}});
  assert.equal(detail.open,true);assert.equal(group.open,true);assert.equal(target.scrolled,true);
  assert.equal((panel?focus:target).focused,true);
  if(panel)assert.equal(panels.find(p=>p.id===panel).hidden,false);
  assert.equal(fetches.length,0);
});

test('resolution evidence is enabled only for resolution and its draft survives mode changes',()=>{
  const handlers={};
  const decision={name:'decision',value:'insufficient_evidence'},evidence={name:'resolution_evidence_ids',value:'new_evidence',disabled:false};
  const block={hidden:false};
  const form={dataset:{draft:'case'},elements:{decision},querySelector:s=>s==='[data-resolution]'?block:evidence,querySelectorAll:()=>[decision,evidence]};
  const root={dataset:{},querySelector:()=>null,querySelectorAll:s=>s==='form[data-operation="disposition"]'||s==='form[data-draft]'?[form]:[]};
  const node=()=>({after(){},addEventListener(){},classList:{toggle(){}}});
  const feedback=node(),dialog=node();
  const document={getElementById:id=>id==='business-root'?root:id==='feedback'?feedback:dialog,createElement:node,
    addEventListener:(type,fn)=>{(handlers[type]??=[]).push(fn);}};
  vm.runInNewContext(fs.readFileSync('backend/src/esg_app/static/js/business.js','utf8').replace(/^import .*?;\n/,''),
    {...client,document,window:{addEventListener(){}},setTimeout,clearTimeout});
  assert.equal(evidence.disabled,true);
  decision.value='resolve';handlers.change[0]({target:{closest:()=>form}});
  assert.equal(evidence.disabled,false);assert.equal(block.hidden,false);
  decision.value='reopen';handlers.change[0]({target:{closest:()=>form}});
  assert.equal(evidence.disabled,true);assert.equal(evidence.value,'new_evidence');
});
