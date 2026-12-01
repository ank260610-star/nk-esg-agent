"""Protected model deployment: synthetic provider only, no real model calls."""
import base64
import hashlib
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

if os.name != 'posix':
    pytest.skip('POSIX runtime entry point', allow_module_level=True)

from esg_app.authenticated_runtime import install_auth, read_private_config, create_runtime
from esg_app.model_budget import ModelBudget, BudgetBlocked
from esg_app.run_jobs import RunStatus
from test_export_ownership import setup


def configuration(tmp_path):
    salt = 'a' * 32
    return dict(username='reviewer', actor='alice', api_key='synthetic-never-sent',
        password_salt=salt, password_hash=hashlib.pbkdf2_hmac('sha256', b'synthetic-long-password', bytes.fromhex(salt), 600_000).hex(),
        database=str(tmp_path/'owner.sqlite3'), budget=str(tmp_path/'budget.sqlite3'),
        sdk_home=str(tmp_path/'sdk-home'), workspace=str(tmp_path/'workspace'),
        patch=str(tmp_path/'sdk-home/tools.yml'), origins=['http://127.0.0.1:18002','https://example.trycloudflare.com'],
        port=18772, cap_micro=5_000_000)


def basic(**extra):
    return {'Authorization':'Basic ' + base64.b64encode(b'reviewer:synthetic-long-password').decode(), **extra}


def secured(tmp_path):
    app, _ = setup(tmp_path)
    with app.state.tasks.transaction() as db:
        raw = json.loads(db.execute("SELECT results FROM tasks WHERE task_id='t'").fetchone()[0])
        raw['owner'] = 'alice'
        db.execute("UPDATE tasks SET results=? WHERE task_id='t'",(json.dumps(raw),))
    app.state.tasks.register_task('foreign',0,{'owner':'bob','report_ids':[]})
    app.state.tasks.issue_agent_token('t','synthetic-token')
    install_auth(app, configuration(tmp_path))
    return app, TestClient(app, base_url='http://127.0.0.1:18002', client=('127.0.0.1',23456))


def test_browser_requires_real_auth_and_never_trusts_identity_cookie(tmp_path):
    app, c = secured(tmp_path)
    assert c.get('/?task_id=t',headers={'X-User':'alice','Cookie':'esg_user=alice'}).status_code == 401
    assert c.get('/?task_id=t',headers=basic(**{'X-User':'bob'})).status_code == 200
    assert c.get('/?task_id=foreign',headers=basic()).status_code == 404
    assert c.get('/?task_id=t',headers=basic(**{'Host':'evil.test'})).status_code == 400
    response = c.get('/?task_id=t',headers=basic())
    assert 'synthetic-never-sent' not in response.text
    assert 'set-cookie' not in response.headers
    assert response.headers['cache-control'] == 'no-store'


def test_sdk_tool_transport_is_internal_owned_and_separate_from_browser(tmp_path):
    app, c = secured(tmp_path)
    body = {'tool':'get_rulebook','arguments':{}}
    assert c.post('/agent/tool',json=body,headers=basic()).status_code == 403
    headers = {'Host':'127.0.0.1:18772','X-Agent-Token':'synthetic-token'}
    assert c.post('/agent/tool',json=body,headers=headers).status_code == 200
    assert c.post('/agent/tool',json=body,headers=dict(headers, **{'CF-Ray':'synthetic'})).status_code == 403
    assert c.post('/agent/tool',json=body,headers=dict(headers, **{'X-Forwarded-For':'127.0.0.1'})).status_code == 403
    remote = TestClient(app, base_url='http://127.0.0.1:18772',client=('203.0.113.2',12345))
    assert remote.post('/agent/tool',json=body,headers=headers).status_code == 403
    app.state.tasks.issue_agent_token('foreign','foreign-token')
    assert c.post('/agent/tool',json=body,headers=dict(headers, **{'X-Agent-Token':'foreign-token'})).status_code == 401


def test_csrf_model_run_and_shared_five_yuan_budget(tmp_path):
    app, c = secured(tmp_path)
    body = {'mode':'question','expected_revision':0}
    assert c.post('/tasks/t/agent-runs',json=body,headers=basic()).status_code == 403
    assert c.post('/tasks/t/agent-runs',json=body,headers=basic(Origin='https://evil.test')).status_code == 403
    assert c.post('/tasks/t/agent-runs',json=body,headers=basic(Origin='https://example.trycloudflare.com')).status_code == 403
    called = []
    def fake(tid,rid,*_):
        called.append(tid)
        app.state.runs.complete(rid,'synthetic answer',0)
    app.state.agent_starter = fake
    response = c.post('/tasks/t/agent-runs',json=body,headers=basic(Origin='http://127.0.0.1:18002'))
    assert response.status_code == 200 and called == ['t']
    first = ModelBudget(tmp_path/'shared-budget',cap_micro=5_000_000)
    first.reserve('sdk',3_000_000)
    restarted = ModelBudget(tmp_path/'shared-budget',cap_micro=5_000_000)
    with pytest.raises(BudgetBlocked):
        restarted.reserve('extractor',2_000_001)


def test_private_config_and_budget_are_explicit(tmp_path):
    path = tmp_path/'runtime.json'
    path.write_text(json.dumps(configuration(tmp_path)))
    path.chmod(0o644)
    with pytest.raises(ValueError,match='mode 600'):
        read_private_config(path)
    path.chmod(0o600)
    assert read_private_config(path)['cap_micro'] == 5_000_000
    config = configuration(tmp_path)
    config['cap_micro'] = 10_000_000
    path.write_text(json.dumps(config))
    assert read_private_config(path)['cap_micro'] == 10_000_000
    for invalid in [0, True, 10_000_001, '10000000']:
        config['cap_micro'] = invalid
        path.write_text(json.dumps(config))
        with pytest.raises(ValueError, match='5 or 10 CNY'):
            read_private_config(path)


def test_interrupted_run_pauses_ledger_without_retry_or_refund(tmp_path,monkeypatch):
    app, _ = setup(tmp_path)
    run = app.state.runs.start('t','original-session',owner='user:alice')
    ledger = ModelBudget(tmp_path/'budget.sqlite3',cap_micro=5_000_000)
    ledger.reserve('sdk',2_500_000)
    app.state.tasks.close()
    import esg_app.harness_runner
    monkeypatch.setattr(esg_app.harness_runner,'build_sdk_kwargs',lambda *_: {})
    monkeypatch.setenv('DEEPSEEK_API_KEY','synthetic-never-sent')
    monkeypatch.setenv('ESG_BUDGET_PATH',str(tmp_path/'budget.sqlite3'))
    monkeypatch.setenv('ESG_BUDGET_CAP_MICRO','5000000')
    monkeypatch.setenv('ESG_BUDGET_CHECKPOINT_MICRO','5000000')
    restored = create_runtime(configuration(tmp_path))
    recovered = restored.state.runs.get(run.run_id)
    assert recovered.status is RunStatus.WAITING_BUDGET
    assert recovered.session_id == 'original-session'
    assert ledger.snapshot()['reserved_micro'] == 2_500_000
    with pytest.raises(BudgetBlocked):
        ledger.reserve('extractor',1)


def test_origin_reload_and_request_size_fail_closed(tmp_path):
    app, _ = setup(tmp_path)
    config = configuration(tmp_path)
    path = tmp_path/'runtime.json'
    path.write_text(json.dumps(config)); path.chmod(0o600)
    config['_config_path'] = str(path)
    install_auth(app,config)
    c = TestClient(app,base_url='https://new-origin.trycloudflare.com')
    assert c.get('/reports/new',headers=basic()).status_code == 400
    updated = read_private_config(path)
    updated['origins'].append('https://new-origin.trycloudflare.com')
    path.write_text(json.dumps(updated))
    assert c.get('/reports/new',headers=basic()).status_code == 200
    assert c.post('/tasks/t/review',content=b'x',headers=basic(Origin='https://new-origin.trycloudflare.com',**{'Content-Length':'1048577'})).status_code == 413
    path.chmod(0o644)
    assert c.get('/reports/new',headers=basic()).status_code == 503


def test_invalid_unicode_login_is_rejected_without_server_error(tmp_path):
    _,c = secured(tmp_path)
    header = 'Basic ' + base64.b64encode('未知:invalid'.encode()).decode()
    assert c.get('/reports/new',headers={'Authorization':header}).status_code == 401


def test_real_runtime_entry_restart_and_exclusive_process_lock(tmp_path):
    import socket
    import subprocess
    import sys
    import time
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen
    app,_ = secured(tmp_path)
    app.state.tasks.close()
    config = configuration(tmp_path)
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1',0))
        config['port'] = reservation.getsockname()[1]
    home = Path(config['sdk_home']); home.mkdir()
    Path(config['workspace']).mkdir()
    Path(config['patch']).write_text('# Synthetic test patch; SDK never invoked\n')
    path = tmp_path/'runtime.json'; path.write_text(json.dumps(config)); path.chmod(0o600)
    command = [sys.executable,'-I','-m','esg_app.authenticated_runtime','--config',str(path)]
    origin = f"http://127.0.0.1:{config['port']}"
    def start():
        process = subprocess.Popen(command,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
        for _ in range(100):
            if process.poll() is not None:
                pytest.fail('Runtime entry failed: ' + process.stderr.read().decode())
            try:
                with urlopen(origin+'/health',timeout=.5) as response:
                    assert json.load(response)['authenticated_runtime'] is True
                return process
            except OSError:
                time.sleep(.05)
        process.terminate(); process.wait(timeout=5)
        pytest.fail('Runtime health timed out')
    for attempt in range(2):
        process = start()
        try:
            headers = basic(Host='127.0.0.1:18002')
            with pytest.raises(HTTPError) as error:
                urlopen(Request(origin+'/?task_id=t',headers={'Host':'127.0.0.1:18002'}))
            assert error.value.code == 401
            with urlopen(Request(origin+'/?task_id=t',headers=headers)) as response:
                html = response.read().decode()
                assert '登录保护已启用' in html
                assert '运行宿主未配置' not in html
            if attempt == 0:
                duplicate = subprocess.run(command,capture_output=True,timeout=5)
                assert duplicate.returncode != 0 and b'BlockingIOError' in duplicate.stderr
        finally:
            process.terminate(); process.wait(timeout=5); process.stderr.close()
    assert ModelBudget(config['budget'],cap_micro=5_000_000).snapshot()['charged_micro'] == 0


def test_https_tunnel_upload_uses_validated_origin_not_forwarded_scheme(tmp_path):
    from test_report_upload import pdf_bytes
    app,c = secured(tmp_path)
    origin = 'https://example.trycloudflare.com'
    response = c.post('/reports/upload',headers=basic(Host='example.trycloudflare.com',Origin=origin,
        **{'CF-Ray':'synthetic','X-Forwarded-Proto':'http','Idempotency-Key':'00000000-0000-4000-8000-000000000001'}),
        data={'company_name':'Synthetic HTTPS upload','report_year':'2024','years':'2024'},
        files={'file':('probe.pdf',pdf_bytes(),'application/pdf')})
    assert response.status_code == 200, response.text
    tid = response.json()['data']['task_id']
    assert app.state.tasks.get(tid).results['owner'] == 'alice'
    assert c.get('/?task_id='+tid,headers=basic()).status_code == 200


@pytest.mark.parametrize('bound_identity', [True, False])
def test_restart_revokes_interrupted_credentials_before_allowing_task_writes(tmp_path, monkeypatch, bound_identity):
    from esg_app.parse_repository import token_identity
    from uuid import uuid4
    app, _ = secured(tmp_path)
    run = app.state.runs.start('t', 'original-session', owner='user:alice')
    app.state.tasks.issue_agent_token('t', 'unrelated-task-token')
    app.state.tasks.issue_agent_token('foreign', 'foreign-token')
    if bound_identity:
        app.state.runs.bind_token(run.run_id, token_identity('synthetic-token'))
    app.state.tasks.close()
    import esg_app.harness_runner
    monkeypatch.setattr(esg_app.harness_runner, 'build_sdk_kwargs', lambda *_: {})
    for key in ('DEEPSEEK_API_KEY', 'ESG_BUDGET_PATH', 'ESG_BUDGET_CAP_MICRO', 'ESG_BUDGET_CHECKPOINT_MICRO'):
        monkeypatch.setenv(key, 'synthetic-previous-value')
    restored = create_runtime(configuration(tmp_path))
    client = TestClient(restored, base_url='http://127.0.0.1:18772', client=('127.0.0.1', 12345))
    headers = {'X-Agent-Token': 'synthetic-token', 'Idempotency-Key': str(uuid4())}
    assert client.post('/agent/tool', headers=headers, json={'tool': 'get_rulebook', 'arguments': {}}).status_code == 401
    args = json.loads((Path(__file__).parents[1] / 'contracts/examples/save_check_proposals.request.json').read_text())
    args.pop('task_id')
    args['expected_revision'] = 0
    assert client.post('/agent/tool', headers=headers, json={'tool': 'save_check_proposals', 'arguments': args}).status_code == 401
    assert restored.state.tasks.get('t').revision == 0
    recovered = restored.state.runs.get(run.run_id)
    assert recovered.status is RunStatus.WAITING_BUDGET and recovered.session_id == 'original-session'
    assert restored.state.tasks.task_for_agent_token('foreign-token') == 'foreign'
    # Legacy runs predate token_identity; conservatively retire this task's tokens.
    assert restored.state.tasks.task_for_agent_token('unrelated-task-token') == ('t' if bound_identity else None)


def test_interrupted_recovery_rolls_back_token_revocation_when_state_save_fails(tmp_path, monkeypatch):
    from esg_app.parse_repository import token_identity
    app, _ = secured(tmp_path)
    run = app.state.runs.start('t', 'original-session', owner='user:alice')
    app.state.runs.bind_token(run.run_id, token_identity('synthetic-token'))
    def fail_save(*_):
        raise RuntimeError('synthetic persistence failure')
    monkeypatch.setattr(app.state.runs, '_save', fail_save)
    with pytest.raises(RuntimeError, match='persistence'):
        app.state.runs.recover_interrupted(run.run_id)
    assert app.state.tasks.task_for_agent_token('synthetic-token') == 't'
    assert app.state.runs.get(run.run_id).status is RunStatus.RUNNING


def test_authorized_ten_cny_runtime_uses_same_cap_and_checkpoint(tmp_path, monkeypatch):
    import os
    from esg_app.authenticated_runtime import create_runtime
    monkeypatch.setattr('esg_app.harness_runner.build_sdk_kwargs', lambda settings: {})
    for key in ('DEEPSEEK_API_KEY', 'ESG_BUDGET_PATH', 'ESG_BUDGET_CAP_MICRO', 'ESG_BUDGET_CHECKPOINT_MICRO'):
        monkeypatch.setenv(key, '')
    config = configuration(tmp_path)
    config['cap_micro'] = 10_000_000
    app = create_runtime(config)
    client = TestClient(app, base_url='http://127.0.0.1:18772')
    assert client.get('/health').json()['model_cap_cny'] == 10
    assert os.environ['ESG_BUDGET_CAP_MICRO'] == '10000000'
    assert os.environ['ESG_BUDGET_CHECKPOINT_MICRO'] == '10000000'
