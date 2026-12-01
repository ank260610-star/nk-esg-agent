"""Real state/progress and cooperative cancellation; no provider calls."""
import json
import threading
from types import SimpleNamespace

from fastapi.testclient import TestClient
from esg_app.main import create_app
from esg_app.config import Settings
from esg_app.parse_repository import token_identity, read_business, save_business
from esg_app.run_jobs import AgentRunStore, RunStatus
from test_agent_host import app_with_task


def owned(tmp_path):
    app,run=app_with_task(tmp_path)
    with app.state.tasks.transaction() as db:
        meta=json.loads(db.execute("SELECT results FROM tasks WHERE task_id='t1'").fetchone()[0]);meta['owner']='alice'
        db.execute("UPDATE tasks SET results=? WHERE task_id='t1'",(json.dumps(meta),))
    return app,run,TestClient(app)


def test_cancel_is_persistent_revokes_only_bound_token_and_keeps_claim(tmp_path):
    app,run,c=owned(tmp_path)
    app.state.tasks.issue_agent_token('t1','own-run-token')
    app.state.tasks.issue_agent_token('t1','other-run-token')
    assert app.state.runs.bind_token(run.run_id,token_identity('own-run-token'))
    response=c.post(f'/tasks/t1/agent-runs/{run.run_id}/cancel',headers={'X-User':'alice'},json={})
    assert response.status_code==200,response.text
    assert response.json()['data']['cancel_requested'] is True
    assert response.json()['data']['status']=='running'
    assert c.post(f'/tasks/t1/agent-runs/{run.run_id}/cancel',headers={'X-User':'alice'},json={}).status_code==200
    assert app.state.tasks.task_for_agent_token('own-run-token') is None
    assert app.state.tasks.task_for_agent_token('other-run-token')=='t1'
    fresh=create_app(Settings(database_path=str(tmp_path/'db')))
    assert fresh.state.runs.get(run.run_id).cancel_requested
    with app.state.tasks.transaction() as db:
        assert db.execute('SELECT run_id FROM agent_run_claims').fetchone()[0]==run.run_id
    # A stale worker completing after cancellation cannot overwrite it with success.
    app.state.runs.complete(run.run_id,'late answer',3)
    assert app.state.runs.get(run.run_id).status is RunStatus.CANCELLED
    next_run=app.state.runs.create_queued('t1','next')
    app.state.runs.fail(run.run_id,'late failure')
    with app.state.tasks.transaction() as db:
        assert db.execute('SELECT run_id FROM agent_run_claims').fetchone()[0]==next_run.run_id


def test_run_read_and_cancel_require_owner_and_user(tmp_path):
    app,run,c=owned(tmp_path);url=f'/tasks/t1/agent-runs/{run.run_id}'
    for method,path in [('get',url),('post',url+'/cancel')]:
        assert getattr(c,method)(path).status_code==401
        assert getattr(c,method)(path,headers={'X-User':'bob'}).status_code==403
        assert getattr(c,method)(path,headers={'X-User':'alice','X-Agent-Token':'fake'}).status_code==403
    assert c.post(url+'/cancel',headers={'X-User':'alice'},json={'task_id':'other'}).status_code==422
    assert c.get(url.replace('/t1/','/foreign/'),headers={'X-User':'alice'}).status_code==404
    app.state.runs.complete(run.run_id,'done',3)
    r=c.post(url+'/cancel',headers={'X-User':'alice'},json={})
    assert r.json()['data']['status']=='completed' and not r.json()['data']['cancel_requested']


def test_queued_cancel_never_starts_and_progress_uses_saved_work(tmp_path):
    app,run,c=owned(tmp_path)
    data=c.get(f'/tasks/t1/agent-runs/{run.run_id}',headers={'X-User':'alice'}).json()['data']
    assert data['progress']['completed']==0 and data['progress']['total']==5
    page=c.get('/?task_id=t1',headers={'X-User':'alice'}).text
    assert 'data-run-progress' in page and '取消本轮运行' in page
    with app.state.tasks.transaction() as db:
        meta=json.loads(db.execute("SELECT results FROM tasks WHERE task_id='t1'").fetchone()[0])
        years=meta['task']['selected_years']
        state=read_business(db,'t1')
        state['records']=[{'metric_id':f'E0{i}','metric_year':y,'is_current':True} for i in range(1,7) for y in years]
        state['records'] += [dict(state['records'][0]),dict(metric_id='E01',metric_year=1900,is_current=True)]
        save_business(db,'t1',state)
    data=c.get(f'/tasks/t1/agent-runs/{run.run_id}',headers={'X-User':'alice'}).json()['data']
    metrics=data['progress']['steps'][1]
    assert metrics['done']==metrics['total']==6*len(years)
    assert data['progress']['completed']==1
    app.state.runs.cancel(run.run_id)
    q=app.state.runs.create_queued('t1','queued')
    app.state.runs.request_cancel(q.run_id)
    assert app.state.runs.mark_running(q.run_id) is False
    app.state.runs.finish_worker(q.run_id)
    assert app.state.runs.get(q.run_id).status is RunStatus.CANCELLED


def test_sdk_host_cancel_during_run_cannot_finish_success(tmp_path,monkeypatch):
    from esg_app.agent_host import make_agent_starter
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-key')
    app,run,c=owned(tmp_path)
    def sdk(*args,**kwargs):
        assert kwargs['cancel_check']() is False
        app.state.runs.request_cancel(run.run_id)
        assert kwargs['cancel_check']() is True
        return SimpleNamespace(finish_reason='completed',final_response='late response')
    make_agent_starter(app,sdk)('t1',run.run_id,'question','{}')
    assert app.state.runs.get(run.run_id).status is RunStatus.CANCELLED


def test_harness_runtime_is_closed_and_reaped_on_cancel(tmp_path,monkeypatch):
    """Exercise actual runner control flow with a fake owned SDK process and gateway."""
    from contextlib import contextmanager
    import sys
    from esg_app import budget_provider
    from esg_app.harness_runner import run_agent
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-key')
    started=threading.Event();cancel=threading.Event();closed=threading.Event();calls=[];errors=[]
    class Harness:
        def __init__(self,**kwargs):pass
        def start(self):pass
        def run(self,*args,**kwargs):
            started.set();assert closed.wait(3)
            raise RuntimeError('owned runtime closed')
        def close(self):calls.append('close');closed.set()
    @contextmanager
    def gateway(*args,**kwargs):
        assert kwargs['cancel_check'] is cancel.is_set or callable(kwargs['cancel_check'])
        yield 'http://127.0.0.1:1','gateway-test-token'
    monkeypatch.setitem(sys.modules,'deepseek_harness',SimpleNamespace(DeepSeekHarness=Harness))
    monkeypatch.setattr(budget_provider,'sdk_gateway',gateway)
    settings=Settings(dsh_home=str(tmp_path/'home'),workspace=str(tmp_path/'workspace'),model='deepseek-flash')
    def worker():
        try:run_agent(settings,'synthetic','session',cancel_check=cancel.is_set)
        except RuntimeError as exc:errors.append(str(exc))
    thread=threading.Thread(target=worker);thread.start();assert started.wait(2)
    cancel.set();thread.join(3)
    assert not thread.is_alive() and closed.is_set() and calls==['close'] and errors


def test_question_progress_is_separate_and_public_cancel_remains_owned(tmp_path):
    from test_public_gate import headers, ORIGIN, SECRET
    app,run,c=owned(tmp_path)
    run.mode='question';app.state.runs.save(run)
    app.state.tasks.issue_agent_token('t1','question-token');app.state.runs.bind_token(run.run_id,token_identity('question-token'))
    c.post('/agent/tool',headers={'X-Agent-Token':'question-token'},json={'tool':'get_task_results','arguments':{}})
    data=c.get(f'/tasks/t1/agent-runs/{run.run_id}',headers={'X-User':'alice'}).json()['data']
    assert data['progress']['total']==2 and data['progress']['completed']==1
    public=TestClient(create_app(Settings(database_path=str(tmp_path/'db'),public_mode=True,public_origin=ORIGIN,proxy_secret=SECRET)),base_url=ORIGIN)
    url=f'/tasks/t1/agent-runs/{run.run_id}/cancel'
    assert public.post(url,headers=headers('bob',Origin=ORIGIN),json={}).status_code==404
    assert public.post(url,headers=headers('alice'),json={}).status_code==403
    assert public.post(url,headers=headers('alice',Origin=ORIGIN),json={}).status_code==200


def test_cancel_racing_completion_has_one_consistent_terminal_state(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    app,run,_=owned(tmp_path)
    other=create_app(Settings(database_path=str(tmp_path/'db')))
    barrier=Barrier(2)
    def cancel():barrier.wait();app.state.runs.request_cancel(run.run_id)
    def complete():barrier.wait();other.state.runs.complete(run.run_id,'done',3)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(cancel),pool.submit(complete)]
        for future in futures:future.result()
    result=app.state.runs.get(run.run_id)
    assert (result.status is RunStatus.COMPLETED and not result.cancel_requested) or (result.status is RunStatus.CANCELLED and result.cancel_requested)
    with app.state.tasks.transaction() as db:assert db.execute('SELECT count(*) FROM agent_run_claims').fetchone()[0]==0
