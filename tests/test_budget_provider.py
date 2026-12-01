import json
from urllib.request import Request,urlopen
from urllib.error import HTTPError
import pytest
from esg_app.budget_provider import completion,sdk_gateway
from esg_app.model_budget import ModelBudget,BudgetBlocked


def payload(stream=False):return dict(model='deepseek-flash',messages=[{'role':'user','content':'synthetic'}],max_tokens=100,stream=stream)


def test_shared_roles_settle_and_default_reject(tmp_path,monkeypatch):
    monkeypatch.setenv('ESG_BUDGET_PATH',str(tmp_path/'cost.sqlite3'))
    called=[]
    def provider(p,key,t):
        called.append(p);return json.dumps({'usage':{'prompt_tokens':100,'completion_tokens':10},'choices':[]}).encode(),'application/json'
    with pytest.raises(BudgetBlocked):completion(payload(),'fake-key',1,'extractor',transport=provider)
    assert not called
    monkeypatch.setenv('ESG_BUDGET_CAP_MICRO','10000000')
    completion(payload(),'fake-key',1,'extractor',transport=provider)
    with sdk_gateway('fake-key',transport=provider)as(url,token):
        req=Request(url+'/chat/completions',data=json.dumps(payload()).encode(),headers={'Authorization':'Bearer '+token})
        assert urlopen(req).status==200
    assert len(called)==2
    assert ModelBudget(tmp_path/'cost.sqlite3').snapshot()['charged_micro']==560


def test_timeout_holds_reservation(tmp_path):
    b=ModelBudget(tmp_path/'cost.sqlite3',cap_micro=10000000)
    def fail(*args):raise TimeoutError()
    with pytest.raises(BudgetBlocked):completion(payload(),'fake',1,'sdk',budget=b,transport=fail)
    assert 0 < b.snapshot()['reserved_micro'] < 200_000
    with pytest.raises(BudgetBlocked):
        ModelBudget(b.path,cap_micro=10000000).reserve('extractor',1)


@pytest.mark.parametrize('body,ctype,protocol', [
    (b'{}','application/json','openai'),
    (b'{"usage":null}','application/json','openai'),
    (b'{"usage":"unknown"}','application/json','openai'),
    (b'{"usage":{}}','application/json','openai'),
    (b'{"usage":{"prompt_tokens":10}}','application/json','openai'),
    (b'{"usage":{"prompt_tokens":true,"completion_tokens":1}}','application/json','openai'),
    (b'not-json','application/json','openai'),
    (b'data: [DONE]\n\n','text/event-stream','openai'),
    (b'data: {broken}\n\n','text/event-stream','openai'),
    (b'data: {"type":"message_start","message":{"usage":{"input_tokens":10}}}\n\n','text/event-stream','anthropic'),
])
def test_unknown_usage_pauses_both_roles_across_restart(tmp_path,body,ctype,protocol):
    b=ModelBudget(tmp_path/'cost.sqlite3',cap_micro=10000000)
    called=[]
    def provider(*args):
        called.append(True)
        return body,ctype
    with pytest.raises((BudgetBlocked,ValueError)):
        completion(payload(),'fake',1,'sdk',budget=b,transport=provider,protocol=protocol)
    snapshot=b.snapshot()
    assert 0 < snapshot['reserved_micro'] < 200_000
    assert snapshot['charged_micro']==0
    restored=ModelBudget(b.path,cap_micro=10000000)
    with pytest.raises(BudgetBlocked):
        completion(payload(),'fake',1,'extractor',budget=restored,transport=provider)
    assert called==[True]


def test_sdk_stream_usage_and_unpriced_model(tmp_path):
    b=ModelBudget(tmp_path/'cost.sqlite3',cap_micro=10000000)
    def stream(*args):return b'data: {"usage":{"prompt_tokens":10,"completion_tokens":5}}\n\ndata: [DONE]\n\n','text/event-stream'
    completion(payload(True),'fake',1,'sdk',budget=b,transport=stream)
    assert b.snapshot()['charged_micro']==60
    wrong=payload();wrong['model']='unpriced'
    with pytest.raises(BudgetBlocked):completion(wrong,'fake',1,'sdk',budget=b,transport=stream)


def test_messages_usage_counts_cached_input_and_delta_output(tmp_path):
    b=ModelBudget(tmp_path/'cost.sqlite3',cap_micro=10000000)
    p=payload(True);p['messages'][0]['content']=[{'type':'text','text':'synthetic'}]
    def stream(*args):
        return (b'data: {"type":"message_start","message":{"usage":{"input_tokens":10,"cache_read_input_tokens":20}}}\n\n'
                b'data: {"type":"message_delta","usage":{"output_tokens":5}}\n\n'
                b'data: {"type":"message_stop"}\n\n'),'text/event-stream'
    completion(p,'fake',1,'sdk',budget=b,transport=stream,protocol='anthropic')
    assert b.snapshot()['charged_micro']==100


def test_messages_gateway_auth_and_budget_rejection(tmp_path,monkeypatch):
    monkeypatch.setenv('ESG_BUDGET_PATH',str(tmp_path/'cost.sqlite3'))
    called=[]
    def provider(*args):called.append(True);return b'{}','application/json'
    with pytest.raises(BudgetBlocked), sdk_gateway('fake-key',transport=provider)as(url,token):
        p=payload();p['messages'][0]['content']=[{'type':'text','text':'synthetic'}]
        req=Request(url+'/v1/messages',data=json.dumps(p).encode(),headers={'x-api-key':token})
        with pytest.raises(HTTPError)as error:urlopen(req)
        assert error.value.code==429
    assert not called


def test_large_resumed_context_uses_a_larger_shared_reservation(tmp_path,monkeypatch):
    path=tmp_path/'cost.sqlite3'
    monkeypatch.setenv('ESG_BUDGET_PATH',str(path))
    monkeypatch.setenv('ESG_BUDGET_CAP_MICRO','5000000')
    p=payload();p['messages'][0]['content']='a'*1_100_000
    wire=json.dumps(p).encode();held=[]
    def provider(*args):
        held.append(ModelBudget(path,cap_micro=5000000).snapshot()['reserved_micro'])
        return json.dumps({'usage':{'prompt_tokens':1_050_000,'completion_tokens':1}}).encode(),'application/json'
    with sdk_gateway('fake-key',transport=provider)as(url,token):
        req=Request(url+'/chat/completions',data=wire,headers={'Authorization':'Bearer '+token})
        with urlopen(req)as response:assert response.status==200
    assert held==[(len(wire)+65_536)*2+100*8]
    snapshot=ModelBudget(path,cap_micro=5000000).snapshot()
    assert snapshot['charged_micro']==2_100_008 and snapshot['reserved_micro']==0


def test_oversized_gateway_request_rejected_before_reservation(tmp_path,monkeypatch):
    path=tmp_path/'cost.sqlite3'
    monkeypatch.setenv('ESG_BUDGET_PATH',str(path))
    monkeypatch.setenv('ESG_BUDGET_CAP_MICRO','5000000')
    called=[]
    def provider(*args):called.append(True);return b'{}','application/json'
    with pytest.raises(BudgetBlocked),sdk_gateway('fake-key',transport=provider)as(url,token):
        req=Request(url+'/chat/completions',data=b'x'*2_000_001,headers={'Authorization':'Bearer '+token})
        with pytest.raises(HTTPError)as error:urlopen(req)
        assert error.value.code==429
    assert not called
    assert ModelBudget(path,cap_micro=5000000).snapshot()['reserved_micro']==0


def sse(*events):
    return b''.join(b'data: ' + (e.encode() if isinstance(e, str) else json.dumps(e).encode())
                    + b'\n\n' for e in events)


START = {'type': 'message_start', 'message': {'usage': {'input_tokens': 10, 'output_tokens': 0}}}
DELTA = {'type': 'message_delta', 'usage': {'output_tokens': 5}}
STOP = {'type': 'message_stop'}
USAGE = {'usage': {'prompt_tokens': 10, 'completion_tokens': 5}}
ERROR = {'type': 'error', 'error': {'type': 'overloaded_error', 'message': 'synthetic'}}


@pytest.mark.parametrize('protocol,body', [
    ('anthropic', sse(START)),
    ('anthropic', sse(START, ERROR)),
    ('anthropic', sse(START, DELTA)),
    ('anthropic', sse(START, STOP)),
    ('anthropic', sse(DELTA, STOP)),
    ('anthropic', sse(START, DELTA, ERROR, STOP)),
    ('anthropic', sse(START, DELTA, STOP, ERROR)),
    ('openai', sse(USAGE)),
    ('openai', sse(USAGE, ERROR, '[DONE]')),
    ('openai', sse(USAGE, {'usage': {}}, '[DONE]')),
    ('openai', sse(USAGE, '[DONE]', ERROR)),
])
def test_incomplete_or_error_stream_holds_budget(tmp_path, protocol, body):
    b = ModelBudget(tmp_path / 'stream.sqlite3', cap_micro=10_000_000)
    with pytest.raises(BudgetBlocked):
        completion(payload(True), 'fake', 1, 'sdk', budget=b,
                   transport=lambda *args: (body, 'text/event-stream'), protocol=protocol)
    assert b.snapshot()['charged_micro'] == 0
    assert 0 < b.snapshot()['reserved_micro'] < 200_000
    for role in ('sdk', 'extractor'):
        with pytest.raises(BudgetBlocked):
            ModelBudget(b.path, cap_micro=10_000_000).reserve(role, 1)


@pytest.mark.parametrize('failure', ['timeout', 'json', 'stream'])
def test_gateway_pause_reaches_host_without_sdk_retry(tmp_path, monkeypatch, failure):
    from test_review_dispositions import setup
    from esg_app.agent_host import make_agent_starter
    from esg_app.run_jobs import RunStatus
    monkeypatch.setenv('ESG_BUDGET_PATH', str(tmp_path / 'cost.sqlite3'))
    monkeypatch.setenv('ESG_BUDGET_CAP_MICRO', '10000000')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'synthetic-unused')
    app, _ = setup(tmp_path)
    run = app.state.runs.start('t', 'same-original-session')
    calls = []
    def provider(*args):
        calls.append(True)
        if failure == 'timeout':
            raise TimeoutError('synthetic-secret-must-not-escape')
        if failure == 'json':
            return b'not-json', 'application/json'
        return sse(START, ERROR), 'text/event-stream'
    def sdk_run(*args, **kwargs):
        with sdk_gateway('fake', transport=provider) as (url, token):
            request = Request(url + '/v1/messages', data=json.dumps(payload(True)).encode(),
                              headers={'x-api-key': token})
            # No retry: the SDK ends on the first provider failure.
            urlopen(request)
    make_agent_starter(app, sdk_run)('t', run.run_id, 'resume', '')
    paused = app.state.runs.get(run.run_id)
    assert paused.status == RunStatus.WAITING_BUDGET
    assert paused.session_id == 'same-original-session'
    assert calls == [True]
    with app.state.tasks.transaction() as db:
        assert db.execute('SELECT COUNT(*) FROM agent_run_claims').fetchone()[0] == 0
    b = ModelBudget(tmp_path / 'cost.sqlite3', cap_micro=10_000_000)
    assert 0 < b.snapshot()['reserved_micro'] < 200_000
    assert b.snapshot()['charged_micro'] == 0
    with pytest.raises(BudgetBlocked):
        b.reserve('extractor', 1)


def test_cancel_blocks_followup_without_refunding_an_inflight_request(tmp_path,monkeypatch):
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setenv('ESG_BUDGET_PATH',str(tmp_path/'cancel-cost.sqlite3'))
    monkeypatch.setenv('ESG_BUDGET_CAP_MICRO','10000000')
    entered,release,cancelled=Event(),Event(),Event()
    calls=[]
    def provider(p,key,t):
        calls.append(p);entered.set();assert release.wait(3)
        return json.dumps({'usage':{'prompt_tokens':100,'completion_tokens':10},'choices':[]}).encode(),'application/json'
    with sdk_gateway('fake-key',transport=provider,cancel_check=cancelled.is_set) as (url,token):
        def send():
            req=Request(url+'/chat/completions',data=json.dumps(payload()).encode(),headers={'Authorization':'Bearer '+token})
            return urlopen(req).status
        with ThreadPoolExecutor(max_workers=1) as pool:
            first=pool.submit(send)
            try:
                assert entered.wait(2)
                cancelled.set()
                with pytest.raises(HTTPError) as exc:send()
                assert exc.value.code==409
                snapshot=ModelBudget(tmp_path/'cancel-cost.sqlite3').snapshot()
                assert snapshot['reserved_micro']>0 and snapshot['charged_micro']==0
            finally:release.set()
            assert first.result()==200
    snapshot=ModelBudget(tmp_path/'cancel-cost.sqlite3').snapshot()
    assert len(calls)==1 and snapshot['charged_micro']==280 and snapshot['reserved_micro']==0
