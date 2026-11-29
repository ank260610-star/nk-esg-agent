import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {decodeResponse} from '../backend/src/esg_app/static/js/business-client.js';

function browser(responses){
  const button={disabled:false,textContent:''},inputs=[{disabled:false}],link={hidden:true};
  const feedback={textContent:''};let submit;
  const form={action:'http://localhost/reports/upload',querySelector:()=>button,querySelectorAll:()=>inputs,
    addEventListener:(_,fn)=>{submit=fn;}};
  const calls=[],destinations=[];let keys=0;
  const context={decodeResponse,document:{getElementById:id=>id==='report-upload'?form:id==='upload-feedback'?feedback:link},
    FormData:class{get(){return {size:100};}},AbortController,setTimeout,clearTimeout,
    crypto:{randomUUID:()=>`key-${++keys}`},window:{location:{assign:url=>destinations.push(url)}},
    fetch:async(url,options)=>{calls.push(options);const next=responses.shift();if(next instanceof Error)throw next;
      return {status:next.status,headers:{get:()=> 'application/json'},json:async()=>next.body};}};
  vm.runInNewContext(fs.readFileSync('backend/src/esg_app/static/js/report-upload.js','utf8').replace(/^import .*?;\n/,''),context);
  return {submit:()=>submit({preventDefault(){}}),calls,button,inputs,feedback,link,destinations};
}
const url='/?task_id=task_'+'a'.repeat(32);
const success={status:200,body:{ok:true,data:{task_url:url},error:null}};

test('upload sends multipart and opens the returned owned task',async()=>{
  const b=browser([success]);await b.submit();
  assert.equal(b.calls[0].headers['Content-Type'],undefined);
  assert.equal(b.calls[0].headers['Idempotency-Key'],'key-1');
  assert.deepEqual(b.destinations,[url]);assert.equal(b.link.hidden,false);
  assert.equal(b.button.disabled,true);
});

test('uncertain upload locks metadata and replays identical body/key',async()=>{
  const b=browser([new Error('offline'),success]);await b.submit();
  assert.equal(b.inputs[0].disabled,true);assert.equal(b.button.disabled,false);
  assert.match(b.feedback.textContent,/核对本次上传/);await b.submit();
  assert.equal(b.calls[0].body,b.calls[1].body);
  assert.equal(b.calls[0].headers['Idempotency-Key'],b.calls[1].headers['Idempotency-Key']);
  assert.deepEqual(b.destinations,[url]);
});

test('definite validation failure restores editing and a corrected upload gets a new key',async()=>{
  const b=browser([{status:422,body:{ok:false,data:null,error:{code:'INVALID_INPUT',message:'报告年度无效'}}},success]);
  await b.submit();assert.equal(b.inputs[0].disabled,false);assert.equal(b.button.disabled,false);
  assert.equal(b.feedback.textContent,'报告年度无效');await b.submit();
  assert.equal(b.calls[1].headers['Idempotency-Key'],'key-2');
});

for (const response of [
  {status:200,body:{ok:true,data:null,error:null}},
  {status:429,body:{ok:false,data:null,error:{code:'UPLOAD_BUSY',message:'Retry the same upload'}}},
]) test(`uncertain/busy ${response.status} preserves the original upload`,async()=>{
  const b=browser([response,success]);await b.submit();
  assert.equal(b.inputs[0].disabled,true);
  assert.match(b.feedback.textContent,/核对本次上传/);
  await b.submit();
  assert.equal(b.calls[1].body,b.calls[0].body);
  assert.equal(b.calls[1].headers['Idempotency-Key'],b.calls[0].headers['Idempotency-Key']);
});
