"""Agent 产物归属必须来自服务端可信发起人，下载鉴权不放松。

全部使用合成任务与假令牌，不调用任何模型。
"""
import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from esg_app.config import Settings
from esg_app.main import create_app
from esg_app.parse_repository import read_business, save_business
from esg_app.retrieval import Evidence, EvidenceStore
from test_metrics import candidate


def setup(tmp_path):
    app = create_app(Settings(database_path=str(tmp_path / 'owner.sqlite3')))
    root = Path(__file__).resolve().parents[1]
    metadata = json.loads((root / 'contracts/examples/get_task_results.success.json').read_text())['data']
    metadata['task'].update(task_id='t', revision=0, report_ids=['r1'])
    metadata['reports'][0].update(report_id='r1', sha256='a' * 64)
    app.state.tasks.register_task('t', 0, metadata)
    app.state.evidence = EvidenceStore([Evidence('ev1', 'r1', 127, None, 'table', '环境数据 2023 100 tCO2e')])
    with app.state.tasks.transaction() as db:
        state = read_business(db, 't')
        r = candidate(metric_id='E01', year=2024, report_id='r1', evidence_ids=['ev1'])
        r.update(record_id='m1_2024', task_id='t', review_state='confirmed',
                 revision=0, is_current=True)
        state['records'].append(r)
        state['checks'] = []
        state['comparisons'] = []
        save_business(db, 't', state)
    return app, TestClient(app)


def issue_agent(app, token, task='t'):
    """模拟服务端签发令牌：把令牌绑定到该任务已认证 run 的发起人。"""
    from esg_app.artifact_ownership import bind_agent_token_owner
    from esg_app.parse_repository import token_identity
    app.state.tasks.issue_agent_token(task, token)
    runs = [r for r in app.state.runs.list_for_task(task)
            if getattr(r, 'owner', None)]
    if runs:
        with app.state.tasks.transaction() as db:
            bind_agent_token_owner(db, token_identity(token), runs[-1].owner)


def agent_export(client, token, key=None):
    return client.post('/agent/tool', headers={'X-Agent-Token': token,
                       'Idempotency-Key': key or str(uuid4())},
                       json={'tool': 'export_analysis', 'arguments': {'expected_revision': 0}})


def user_export(client, user, key=None):
    return client.post('/tasks/t/exports', headers={'X-User': user,
                       'Idempotency-Key': key or str(uuid4())},
                       json={'expected_revision': 0})


def download(client, artifact_id, user):
    return client.get('/api/artifacts/' + artifact_id, headers={'X-User': user})


def create_run_with_owner(app, owner='user:ankun', task='t'):
    """模拟已认证用户发起真实 run：必须在服务端持久记录发起人。"""
    run = app.state.runs.create_queued(task, session_id='sess_test', owner=owner)
    app.state.runs.mark_running(run.run_id)
    return run


class TestAgentExportOwnership:
    def test_agent_export_owned_by_run_initiator_downloadable(self, tmp_path):
        app, client = setup(tmp_path)
        create_run_with_owner(app, 'user:ankun')
        token = 'agent-token-1'
        issue_agent(app, token)
        resp = agent_export(client, token)
        assert resp.status_code == 200, resp.text
        artifacts = resp.json()['data']['artifacts']
        assert len(artifacts) == 3
        for a in artifacts:
            got = download(client, a['artifact_id'], 'ankun')
            assert got.status_code == 200, (a['artifact_id'], got.status_code, got.text)
            assert got.headers['x-artifact-revision'] == '0'

    def test_cross_user_and_cross_task_denied(self, tmp_path):
        app, client = setup(tmp_path)
        create_run_with_owner(app, 'user:ankun')
        token = 'agent-token-2'
        issue_agent(app, token)
        artifacts = agent_export(client, token).json()['data']['artifacts']
        for a in artifacts:
            assert download(client, a['artifact_id'], 'someone_else').status_code == 404
            assert download(client, a['artifact_id'], 'local_user').status_code == 404

    def test_forged_owner_argument_cannot_expand_access(self, tmp_path):
        app, client = setup(tmp_path)
        create_run_with_owner(app, 'user:ankun')
        token = 'agent-token-3'
        issue_agent(app, token)
        resp = client.post('/agent/tool', headers={'X-Agent-Token': token,
                           'Idempotency-Key': str(uuid4())},
                           json={'tool': 'export_analysis',
                                 'arguments': {'expected_revision': 0,
                                               'owner': 'user:attacker',
                                               'user_identity': 'user:attacker'}})
        # 契约层直接拒绝伪造字段，owner 不能由客户端指定。
        assert resp.status_code == 422, resp.text
        assert resp.json()['error']['code'] == 'INVALID_INPUT'
        # 合法导出仍只归属服务端发起人，attacker 无从访问。
        good = agent_export(client, token)
        for a in good.json()['data']['artifacts']:
            assert download(client, a['artifact_id'], 'attacker').status_code == 404
            assert download(client, a['artifact_id'], 'ankun').status_code == 200

    def test_no_trusted_initiator_is_not_local_user(self, tmp_path):
        app, client = setup(tmp_path)
        # 没有可信 run 发起人时，Agent 导出不得退化为 user:local_user
        token = 'agent-token-4'
        issue_agent(app, token)
        resp = agent_export(client, token)
        assert resp.status_code == 200, resp.text
        artifacts = resp.json()['data']['artifacts']
        for a in artifacts:
            assert download(client, a['artifact_id'], 'local_user').status_code == 404

    def test_unresolved_artifact_cannot_be_downloaded_by_forged_identity(self, tmp_path):
        """无归属产物对任何伪造身份都不可下载（哨兵不以 user: 开头）。"""
        from esg_app.artifact_ownership import UNRESOLVED_OWNER

        app, client = setup(tmp_path)
        token = 'agent-token-orphan'
        issue_agent(app, token)  # 无 run owner 绑定 → 落哨兵
        resp = agent_export(client, token)
        assert resp.status_code == 200, resp.text
        artifacts = resp.json()['data']['artifacts']
        assert artifacts
        # 哨兵刻意不以 user: 开头，下载侧永远无法用 'user:'+actor 命中。
        assert not UNRESOLVED_OWNER.startswith('user:')
        # 逐一尝试各种伪造 X-User（含旧的哨兵字符串），全部 404。
        for actor in ['__unresolved__', UNRESOLVED_OWNER, 'local_user',
                      'ankun', 'admin', 'anyone']:
            for a in artifacts:
                r = download(client, a['artifact_id'], actor)
                assert r.status_code == 404, (actor, a['artifact_id'], r.status_code)
        # 空身份与无 header 均 401（鉴权未放松）。
        for a in artifacts:
            assert download(client, a['artifact_id'], '').status_code == 401
            assert client.get('/api/artifacts/' + a['artifact_id']).status_code == 401

    def test_agent_token_and_anonymous_cannot_use_download_route(self, tmp_path):
        app, client = setup(tmp_path)
        create_run_with_owner(app, 'user:ankun')
        token = 'agent-token-5'
        issue_agent(app, token)
        a = agent_export(client, token).json()['data']['artifacts'][0]
        assert client.get('/api/artifacts/' + a['artifact_id'],
                          headers={'X-Agent-Token': token}).status_code == 403
        assert client.get('/api/artifacts/' + a['artifact_id']).status_code == 401

    def test_restart_keeps_ownership_and_isolation(self, tmp_path):
        app, client = setup(tmp_path)
        create_run_with_owner(app, 'user:ankun')
        token = 'agent-token-6'
        issue_agent(app, token)
        artifacts = agent_export(client, token).json()['data']['artifacts']
        db_path = tmp_path / 'owner.sqlite3'
        # 重建 app 指向同一数据库与产物目录，模拟重开应用
        app2 = create_app(Settings(database_path=str(db_path)))
        client2 = TestClient(app2)
        for a in artifacts:
            assert client2.get('/api/artifacts/' + a['artifact_id'],
                               headers={'X-User': 'ankun'}).status_code == 200
            assert client2.get('/api/artifacts/' + a['artifact_id'],
                               headers={'X-User': 'other'}).status_code == 404

    def test_user_export_and_idempotency_unchanged(self, tmp_path):
        app, client = setup(tmp_path)
        resp = user_export(client, 'ankun')
        assert resp.status_code == 200, resp.text
        a = resp.json()['data']['artifacts'][0]
        assert download(client, a['artifact_id'], 'ankun').status_code == 200
        assert download(client, a['artifact_id'], 'other').status_code == 404
        key = str(uuid4())
        first = user_export(client, 'ankun', key)
        second = user_export(client, 'ankun', key)
        assert first.json()['data'] == second.json()['data']


class TestHistoricalMigration:
    def test_migration_requires_evidence_and_preserves_hash(self, tmp_path):
        from esg_app.artifact_ownership import migrate_agent_artifact_owner

        app, client = setup(tmp_path)
        create_run_with_owner(app, 'user:ankun')
        token = 'agent-token-7'
        issue_agent(app, token)
        artifacts = agent_export(client, token).json()['data']['artifacts']
        target = artifacts[0]
        # 直接把元数据改成错误归属，模拟历史遗留
        with app.state.tasks.transaction() as db:
            row = db.execute('SELECT task_id,metadata FROM artifacts WHERE artifact_id=?',
                             (target['artifact_id'],)).fetchone()
            meta = json.loads(row[1])
            meta['user_identity'] = 'user:local_user'
            db.execute('UPDATE artifacts SET metadata=? WHERE artifact_id=?',
                       (json.dumps(meta), target['artifact_id']))
        orig_content = app.state.artifacts.get_content(target['artifact_id'])
        # 无证据的批量迁移被拒绝
        report = migrate_agent_artifact_owner(app, {target['artifact_id']: None})
        assert report['migrated'] == []
        assert report['rejected']
        # 有可信证据的限定迁移成功且内容哈希不变
        report = migrate_agent_artifact_owner(
            app, {target['artifact_id']: {'owner': 'user:ankun',
                                         'evidence': 'signed-run-audit'}})
        assert report['migrated'] == [target['artifact_id']]
        assert app.state.artifacts.get_content(target['artifact_id']) == orig_content
        assert download(client, target['artifact_id'], 'ankun').status_code == 200
        assert download(client, target['artifact_id'], 'other').status_code == 404
        # 幂等重放不再产生新变更
        again = migrate_agent_artifact_owner(
            app, {target['artifact_id']: {'owner': 'user:ankun',
                                         'evidence': 'signed-run-audit'}})
        assert again['migrated'] == []


def test_actual_user_route_binds_run_and_agent_export(tmp_path, monkeypatch):
    from threading import Event
    from types import SimpleNamespace
    from esg_app.agent_host import make_agent_starter
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'synthetic-unused')
    app, client = setup(tmp_path)
    finished = Event()
    produced = []
    def sdk_run(settings, prompt, session_id, **kwargs):
        token = kwargs['token']
        assert client.post('/agent/tool', headers={'X-Agent-Token': token},
                           json={'tool': 'get_task_results', 'arguments': {}}).status_code == 200
        produced.extend(agent_export(client, token).json()['data']['artifacts'])
        return SimpleNamespace(finish_reason='completed', final_response='synthetic')
    starter = make_agent_starter(app, sdk_run)
    def finish(*args):
        try:
            return starter(*args)
        finally:
            finished.set()
    app.state.agent_starter = finish
    response = client.post('/tasks/t/agent-runs', headers={'X-User': 'ankun'},
                           json={'expected_revision': 0, 'owner': 'user:attacker'})
    assert response.status_code == 200 and finished.wait(5)
    run_id = response.json()['data']['run_id']
    assert app.state.runs.get(run_id).owner == 'user:ankun'
    fresh = create_app(Settings(database_path=str(tmp_path / 'owner.sqlite3')))
    assert fresh.state.runs.get(run_id).owner == 'user:ankun'
    for artifact in produced:
        assert download(TestClient(fresh), artifact['artifact_id'], 'ankun').status_code == 200
        assert download(TestClient(fresh), artifact['artifact_id'], 'attacker').status_code == 404


def test_owner_binding_cannot_resolve_for_another_task(tmp_path):
    from esg_app.artifact_ownership import resolve_agent_owner, UNRESOLVED_OWNER
    from esg_app.parse_repository import token_identity
    app, _ = setup(tmp_path)
    create_run_with_owner(app)
    issue_agent(app, 'task-scoped-token')
    app.state.tasks.register_task('other', 0, {'task': {'task_id': 'other'}})
    with app.state.tasks.transaction() as db:
        assert resolve_agent_owner(db, token_identity('task-scoped-token'), 'other') == UNRESOLVED_OWNER


def test_task_ownership_is_checked_before_run_and_download(tmp_path):
    app, client = setup(tmp_path)
    artifacts = user_export(client, 'ankun').json()['data']['artifacts']
    with app.state.tasks.transaction() as db:
        metadata = json.loads(db.execute("SELECT results FROM tasks WHERE task_id='t'").fetchone()[0])
        metadata['task']['owner'] = 'other'
        db.execute("UPDATE tasks SET results=? WHERE task_id='t'", (json.dumps(metadata),))
    assert client.post('/tasks/t/agent-runs', headers={'X-User': 'ankun'},
                       json={'expected_revision': 0}).status_code == 403
    assert download(client, artifacts[0]['artifact_id'], 'ankun').status_code == 404


def test_migration_cannot_reassign_a_user_export(tmp_path):
    from esg_app.artifact_ownership import migrate_agent_artifact_owner
    app, client = setup(tmp_path)
    artifact = user_export(client, 'ankun').json()['data']['artifacts'][0]
    report = migrate_agent_artifact_owner(app, {artifact['artifact_id']: {
        'owner': 'user:other', 'evidence': 'operator supplied text'}})
    assert not report['migrated'] and report['rejected']
    assert download(client, artifact['artifact_id'], 'ankun').status_code == 200
    assert download(client, artifact['artifact_id'], 'other').status_code == 404


def test_migration_dry_run_is_read_only_and_checks_real_evidence(tmp_path):
    import hashlib
    import subprocess
    import sys
    app, client = setup(tmp_path)
    issue_agent(app, 'legacy-unresolved-token')
    artifact = agent_export(client, 'legacy-unresolved-token').json()['data']['artifacts'][0]
    with app.state.tasks.transaction() as db:
        db.execute('DROP TABLE agent_token_owners')
        db.execute('DROP TABLE artifact_owner_migrations')
    database = tmp_path / 'owner.sqlite3'
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    evidence = tmp_path / 'evidence.json'
    evidence.write_text(json.dumps({artifact['artifact_id']: {'owner': 'user:ankun', 'evidence': 'signed audit'}}))
    cli = Path(__file__).resolve().parents[1] / 'scripts/migrate_artifact_owner.py'
    result = subprocess.run([sys.executable, str(cli), '--db', str(database), '--evidence',
                             str(evidence), '--audit-out', str(tmp_path / 'audit.jsonl')],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    preview = json.loads(result.stdout)
    assert preview['result']['would_migrate'] == [artifact['artifact_id']]
    assert preview['result']['migrated'] == []
    # Apply uses the same checks and emits per-artifact audit outcomes, including rejects.
    evidence.write_text(json.dumps({
        artifact['artifact_id']: {'owner': 'user:ankun', 'evidence': 'signed audit'},
        'art_missing': None,
    }))
    applied = subprocess.run([sys.executable, str(cli), '--db', str(database), '--evidence',
                              str(evidence), '--audit-out', str(tmp_path / 'audit.jsonl'), '--apply'],
                             capture_output=True, text=True)
    assert applied.returncode == 1, applied.stderr  # Partial rejection is visible to operators.
    assert json.loads(applied.stdout)['result']['migrated'] == [artifact['artifact_id']]
    entries = [json.loads(line) for line in (tmp_path / 'audit.jsonl').read_text().splitlines()]
    assert [entry['outcome'] for entry in entries] == ['would_migrate', 'migrated', 'not_found']
    fresh = create_app(Settings(database_path=str(database)))
    assert fresh.state.tasks.get('t').revision == 0
    assert download(TestClient(fresh), artifact['artifact_id'], 'ankun').status_code == 200


def test_migration_cli_rejects_nonexistent_database(tmp_path):
    import subprocess
    import sys
    evidence = tmp_path / 'evidence.json'
    evidence.write_text('{"art_missing": null}')
    missing = tmp_path / 'missing.sqlite3'
    cli = Path(__file__).resolve().parents[1] / 'scripts/migrate_artifact_owner.py'
    result = subprocess.run([sys.executable, str(cli), '--db', str(missing), '--evidence',
                             str(evidence), '--audit-out', str(tmp_path / 'audit.jsonl')],
                            capture_output=True, text=True)
    assert result.returncode != 0 and not missing.exists()


def test_agent_export_replay_survives_independent_restart(tmp_path):
    app, client = setup(tmp_path)
    create_run_with_owner(app)
    issue_agent(app, 'replay-token')
    key = str(uuid4())
    first = agent_export(client, 'replay-token', key)
    fresh = create_app(Settings(database_path=str(tmp_path / 'owner.sqlite3')))
    second = agent_export(TestClient(fresh), 'replay-token', key)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    for artifact in second.json()['data']['artifacts']:
        assert download(TestClient(fresh), artifact['artifact_id'], 'ankun').status_code == 200


def test_legacy_owner_mapping_rejects_conflicting_replay_and_tampered_bytes(tmp_path):
    from esg_app.artifact_ownership import migrate_agent_artifact_owner
    app, client = setup(tmp_path)
    issue_agent(app, 'legacy-token')
    artifacts = agent_export(client, 'legacy-token').json()['data']['artifacts']
    spec = {'owner': 'user:ankun', 'evidence': 'verified operator run evidence'}
    aid = artifacts[0]['artifact_id']
    assert migrate_agent_artifact_owner(app, {aid: spec})['migrated'] == [aid]
    report = migrate_agent_artifact_owner(app, {aid: {**spec, 'owner': 'user:other'}})
    assert report['rejected'][0]['reason'] == 'migration_conflict'
    assert download(client, aid, 'ankun').status_code == 200
    second = artifacts[1]['artifact_id']
    meta = app.state.artifacts.get_meta(second)
    Path(meta['_path']).write_bytes(b'tampered synthetic content')
    report = migrate_agent_artifact_owner(app, {second: spec})
    assert report['rejected'][0]['reason'] == 'hash_mismatch'
    assert app.state.tasks.get('t').revision == 0


def test_migration_cannot_reassign_even_a_local_user_user_export(tmp_path):
    from esg_app.artifact_ownership import migrate_agent_artifact_owner
    app, client = setup(tmp_path)
    aid = user_export(client, 'local_user').json()['data']['artifacts'][0]['artifact_id']
    report = migrate_agent_artifact_owner(app, {aid: {'owner': 'user:ankun', 'evidence': 'text'}})
    assert report['rejected'][0]['reason'] == 'agent_provenance_missing'
    assert download(client, aid, 'local_user').status_code == 200


def test_migration_does_not_overwrite_a_changed_metadata_snapshot(tmp_path, monkeypatch):
    from esg_app.artifact_ownership import migrate_agent_artifact_owner
    app, client = setup(tmp_path)
    issue_agent(app, 'snapshot-token')
    aid = agent_export(client, 'snapshot-token').json()['data']['artifacts'][0]['artifact_id']
    original = app.state.artifacts.get_content
    def changed(identifier):
        content = original(identifier)
        with app.state.tasks.transaction() as db:
            meta = json.loads(db.execute('SELECT metadata FROM artifacts WHERE artifact_id=?', (aid,)).fetchone()[0])
            meta['revision'] = 9
            db.execute('UPDATE artifacts SET metadata=? WHERE artifact_id=?', (json.dumps(meta), aid))
        return content
    monkeypatch.setattr(app.state.artifacts, 'get_content', changed)
    report = migrate_agent_artifact_owner(app, {aid: {'owner': 'user:ankun', 'evidence': 'text'}})
    assert report['rejected'][0]['reason'] == 'metadata_changed'
    assert app.state.artifacts.get_meta(aid)['revision'] == 9


def test_agent_export_respects_public_gateway_identity(tmp_path):
    app, client = setup(tmp_path)
    with app.state.tasks.transaction() as db:
        meta = json.loads(db.execute("SELECT results FROM tasks WHERE task_id='t'").fetchone()[0])
        meta['task']['owner'] = 'ankun'
        db.execute("UPDATE tasks SET results=? WHERE task_id='t'", (json.dumps(meta),))
    create_run_with_owner(app)
    issue_agent(app, 'public-token')
    aid = agent_export(client, 'public-token').json()['data']['artifacts'][0]['artifact_id']
    secret = 'synthetic-proxy-secret-32-characters-long'
    public = TestClient(create_app(Settings(database_path=str(tmp_path / 'owner.sqlite3'),
        public_mode=True, public_origin='https://example.test', proxy_secret=secret)))
    headers = {'Host': 'example.test', 'X-ESG-Proxy-Secret': secret, 'X-ESG-User': 'ankun'}
    assert public.get('/api/artifacts/' + aid, headers={**headers, 'X-User': 'other'}).status_code == 200
    assert public.get('/api/artifacts/' + aid, headers={**headers, 'X-ESG-User': 'other', 'X-User': 'ankun'}).status_code == 404
    assert public.get('/api/artifacts/' + aid, headers={'X-User': 'ankun'}).status_code == 401


def test_migration_preserves_stale_artifact_and_reopens_with_audit(tmp_path):
    from esg_app.artifact_ownership import migrate_agent_artifact_owner
    app, client = setup(tmp_path)
    issue_agent(app, 'stale-legacy-token')
    aid = agent_export(client, 'stale-legacy-token').json()['data']['artifacts'][0]['artifact_id']
    content = app.state.artifacts.get_content(aid)
    app.state.tasks.get('t').revision = 1
    report = migrate_agent_artifact_owner(app, {aid: {'owner': 'user:ankun', 'evidence': 'verified run evidence'}})
    assert report['migrated'] == [aid]
    fresh = create_app(Settings(database_path=str(tmp_path / 'owner.sqlite3')))
    assert fresh.state.artifacts.get_content(aid) == content
    assert fresh.state.tasks.get('t').revision == 1
    assert fresh.state.artifacts.get_meta(aid)['is_current'] is False
    response = download(TestClient(fresh), aid, 'ankun')
    assert response.status_code == 200 and response.headers['x-artifact-current'] == 'false'
    with fresh.state.tasks.transaction() as db:
        assert db.execute('SELECT to_owner,evidence FROM artifact_owner_migrations WHERE artifact_id=?', (aid,)).fetchone() == ('user:ankun', 'verified run evidence')
