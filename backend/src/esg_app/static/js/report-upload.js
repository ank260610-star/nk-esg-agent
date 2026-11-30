import {decodeResponse} from './business-client.js';

const form=document.getElementById('report-upload');
const feedback=document.getElementById('upload-feedback');
const link=document.getElementById('uploaded-task');
const button=form.querySelector('button[type=submit]');
let saved=null, pending=false;
const dialog=document.getElementById('upload-dialog');
if(typeof dialog?.showModal==='function'){
  let opener=null;
  document.addEventListener('click',event=>{
    const trigger=event.target.closest('[data-upload-open]');
    if(trigger){event.preventDefault();opener=trigger;dialog.showModal();return;}
    if(event.target.closest('[data-upload-close]')){
      if(pending){feedback.textContent='正在上传并核对结果，请等待完成后关闭。';return;}
      dialog.close();
    }
  });
  dialog.addEventListener('cancel',event=>{
    if(pending){event.preventDefault();feedback.textContent='正在上传并核对结果，请等待完成后关闭。';}
  });
  dialog.addEventListener('close',()=>{
    const target=opener?.isConnected?opener:document.querySelector('[data-upload-open]');
    target?.focus();
  });
}
form.addEventListener('submit',async event=>{
  event.preventDefault();if(pending)return;
  if(!saved){
    const body=new FormData(form),file=body.get('file');
    if(!file||file.size===0||file.size>50*1024*1024){feedback.textContent='请选择不超过50 MiB的 PDF。';return;}
    saved={body,key:crypto.randomUUID()};
  }
  pending=true;button.disabled=true;
  form.querySelectorAll('input').forEach(input=>{input.disabled=true;});
  feedback.textContent='正在上传并校验报告，请保留此页面…';
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),120000);
  let confirmed=false,uncertain=false;
  try{
    const response=await fetch(form.action,{method:'POST',body:saved.body,credentials:'same-origin',
      redirect:'error',signal:controller.signal,headers:{'Idempotency-Key':saved.key,Accept:'application/json'}});
    if(!response.headers.get('content-type')?.includes('application/json'))throw new Error('未取得有效上传结果。');
    const payload=await response.json();
    if(response.status>=500){uncertain=true;throw new Error('服务端暂不可用，需核对本次上传结果。');}
    let data;
    try{data=decodeResponse(response.status,payload);}catch(error){
      // Uncertain results and temporary admission failures must retain the upload key.
      uncertain=error.uncertain || response.status===429 || error.code==='IDEMPOTENCY_CONFLICT';throw error;
    }
    if(!/^\/\?task_id=task_[a-f0-9]{32}$/.test(data.task_url))throw new Error('任务链接无效，请核对上传结果。');
    confirmed=true;link.href=data.task_url;link.hidden=false;
    feedback.textContent='报告已保存，任务已创建。正在打开任务；上传成功不等于分析完成。';
    button.textContent='任务已创建';window.location.assign(data.task_url);
  }catch(error){
    uncertain ||= !(error.code); // Network/timeout/invalid-response: replay the same upload key.
    feedback.textContent=uncertain?`${error.message} 请点击“核对本次上传”，使用同一请求重试，避免重复创建。`:error.message;
    if(!uncertain){saved=null;form.querySelectorAll('input').forEach(input=>{input.disabled=false;});}
    button.textContent=uncertain?'核对本次上传':'上传并创建任务';
  }finally{clearTimeout(timeout);pending=false;button.disabled=confirmed;}
});
