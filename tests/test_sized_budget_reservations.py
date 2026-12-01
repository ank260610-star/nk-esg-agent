"""Request-sized admission must preserve the same cumulative ledger and hard cap."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import pytest
from esg_app.budget_provider import completion, sdk_gateway
from esg_app.model_budget import BudgetBlocked, ModelBudget


def request_payload(text='synthetic'):
    return {'model':'deepseek-flash','messages':[{'role':'user','content':text}], 'max_tokens':49152}


@pytest.mark.parametrize('role',['sdk','extractor'])
def test_small_request_can_use_remaining_budget_below_old_flat_reserve(tmp_path, role):
    ledger=ModelBudget(tmp_path/'budget',cap_micro=5_000_000)
    previous=ledger.reserve('sdk',2_744_846);ledger.settle(previous,2_744_846)
    called=[]
    def provider(*args):
        snapshot=ledger.snapshot();called.append(snapshot)
        assert 0 < snapshot['reserved_micro'] < 1_000_000
        assert snapshot['charged_micro']+snapshot['reserved_micro'] <= 5_000_000
        return b'{"usage":{"prompt_tokens":100,"completion_tokens":10}}','application/json'
    completion(request_payload(),'synthetic',1,role,budget=ledger,transport=provider)
    assert len(called)==1
    assert ledger.snapshot()['charged_micro']==2_744_846+280
    assert ledger.snapshot()['reserved_micro']==0


def test_utf8_tool_and_system_text_grow_reservation(tmp_path):
    ledger=ModelBudget(tmp_path/'budget',cap_micro=5_000_000);held=[]
    def provider(*args):
        held.append(ledger.snapshot()['reserved_micro'])
        return b'{"usage":{"prompt_tokens":100,"completion_tokens":10}}','application/json'
    small=request_payload()
    large=request_payload('环境披露' * 5000)
    large['messages'].insert(0,{'role':'system','content':'规则说明'*3000})
    large['tools']=[{'type':'function','function':{'name':'lookup','description':'证据定义'*3000,'parameters':{'type':'object'}}}]
    for payload in [small,large]:completion(payload,'synthetic',1,'sdk',budget=ledger,transport=provider)
    assert held[1]>held[0]+200_000
    assert ledger.snapshot()['reserved_micro']==0


@pytest.mark.parametrize('protocol',['openai','anthropic'])
def test_usage_above_request_bound_stays_held(tmp_path,protocol):
    ledger=ModelBudget(tmp_path/'budget',cap_micro=5_000_000)
    usage={'prompt_tokens':100_000,'completion_tokens':1} if protocol=='openai' else {'input_tokens':1,'cache_read_input_tokens':100_000,'output_tokens':1}
    def provider(*args):return json.dumps({'usage':usage}).encode(),'application/json'
    with pytest.raises(BudgetBlocked):completion(request_payload(),'synthetic',1,'sdk',budget=ledger,transport=provider,protocol=protocol)
    assert 0<ledger.snapshot()['reserved_micro']<1_000_000
    assert ledger.snapshot()['charged_micro']==0
    with pytest.raises(BudgetBlocked) as error:ledger.reserve('extractor',1)
    assert error.value.reason=='reconciliation'


def test_concurrent_sdk_and_extractor_still_obey_remaining_cap(tmp_path):
    ledger=ModelBudget(tmp_path/'budget',cap_micro=5_000_000)
    previous=ledger.reserve('sdk',4_000_000);ledger.settle(previous,4_000_000)
    start=Barrier(8);entered=Event();release=Event();rejected=Event();lock=Lock();denied=[];calls=[]
    def provider(*args):
        calls.append(True);entered.set();assert release.wait(5)
        return b'{"usage":{"prompt_tokens":100,"completion_tokens":10}}','application/json'
    def send(i):
        start.wait()
        try:
            completion(request_payload(),'synthetic',1,'sdk' if i%2 else 'extractor',budget=ledger,transport=provider)
            return True
        except BudgetBlocked:
            with lock:
                denied.append(i)
                if len(denied)==7:rejected.set()
            return False
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures=[pool.submit(send,i) for i in range(8)]
        try:
            assert entered.wait(5) and rejected.wait(5)
            snap=ledger.snapshot();assert snap['charged_micro']+snap['reserved_micro']<=5_000_000
        finally:release.set()
        assert sum(f.result() for f in futures)==1
    assert calls==[True] and ledger.snapshot()['charged_micro']==4_000_280


def test_gateway_keeps_reason_and_host_page_explains_pause(tmp_path,monkeypatch):
    from test_review_dispositions import setup
    from esg_app.agent_host import make_agent_starter
    monkeypatch.setenv('ESG_BUDGET_PATH',str(tmp_path/'budget'))
    monkeypatch.setenv('ESG_BUDGET_CAP_MICRO','5000000')
    monkeypatch.setenv('DEEPSEEK_API_KEY','synthetic-never-sent')
    ledger=ModelBudget(tmp_path/'budget',cap_micro=5_000_000)
    previous=ledger.reserve('sdk',4_900_000);ledger.settle(previous,4_900_000)
    app,client=setup(tmp_path);run=app.state.runs.start('t','same-original-session')
    called=[]
    def sdk(*args,**kwargs):
        with sdk_gateway('synthetic',transport=lambda *a:called.append(True)) as (base,token):
            with pytest.raises(HTTPError):urlopen(Request(base+'/chat/completions',data=json.dumps(request_payload()).encode(),headers={'Authorization':'Bearer '+token}))
    make_agent_starter(app,sdk)('t',run.run_id,'resume','')
    paused=app.state.runs.get(run.run_id)
    assert paused.status.value=='waiting_budget' and paused.session_id=='same-original-session'
    assert '剩余额度0.100000元' in paused.answer and '本次请求最多需预留' in paused.answer
    assert '尚未发送' in paused.answer and not called
    page=client.get('/?task_id=t').text
    assert '费用保护暂停' in page and '剩余额度0.100000元' in page
    assert '暂停不等于已花完额度' in page
    import re
    assert re.search(r'<button type="submit"\s+disabled>启动分析</button>',page)
