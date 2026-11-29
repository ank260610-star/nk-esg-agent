"""Upload -> persisted task -> real domain APIs -> scoring, using synthetic models only."""
import io
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

from esg_app.config import Settings
from esg_app.main import create_app
from esg_app.parse_repository import read_business


def pdf_bytes():
    stream = io.BytesIO()
    pdf = canvas.Canvas(stream)
    pdf.drawString(40, 700, 'Synthetic company: Scope 1 emissions 2024 100.00 tCO2e')
    pdf.save()
    return stream.getvalue()


@pytest.fixture
def uploaded_app(tmp_path):
    app = create_app(Settings(database_path=str(tmp_path / 'upload.sqlite3')))
    return app, TestClient(app)


def upload(client, raw=None, key=None, actor='alice', **fields):
    data = dict(company_name='合成企业', report_year='2024', years='2023,2024')
    data.update(fields)
    return client.post('/reports/upload', headers={'X-User': actor, 'Idempotency-Key': key or str(uuid4())},
                       data=data,
                       files={'file': ('report.pdf', pdf_bytes() if raw is None else raw, 'application/pdf')})


def test_upload_creates_owned_task_and_survives_restart(uploaded_app, tmp_path):
    app, client = uploaded_app
    client.get('/reports/new')
    raw = pdf_bytes()
    response = upload(client, raw)
    assert response.status_code == 200, response.text
    result = response.json()['data']
    task = app.state.tasks.get(result['task_id'])
    assert task.results['owner'] == 'alice'
    assert task.results['task']['selected_years'] == [2023, 2024]
    assert task.revision == 0
    path = app.state.tasks.report_path(result['report_id'])
    assert path.read_bytes() == raw
    assert str(tmp_path) not in response.text
    fresh = TestClient(create_app(app.state.settings))
    assert fresh.get(result['task_url'], headers={'X-User': 'alice'}).status_code == 200
    assert fresh.get(result['task_url'], headers={'X-User': 'bob'}).status_code == 404
    assert result['task_id'] not in fresh.get('/', headers={'X-User': 'bob'}).text
    assert fresh.get('/api/reports/' + result['report_id'] + '/pdf', headers={'X-User': 'alice'}).status_code == 200
    assert fresh.get('/api/reports/' + result['report_id'] + '/pdf', headers={'X-User': 'bob'}).status_code == 404


def test_idempotent_upload_replay_conflict_and_concurrency(uploaded_app):
    app, client = uploaded_app
    raw, key = pdf_bytes(), str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: upload(client, raw, key), range(2)))
    assert all(r.status_code in (200, 429) for r in results)
    results = [upload(client, raw, key) if r.status_code == 429 else r for r in results]
    assert [r.status_code for r in results] == [200, 200]
    assert results[0].json() == results[1].json()
    fresh = TestClient(create_app(app.state.settings))
    assert upload(fresh, raw, key).json() == results[0].json()
    changed = fresh.post('/reports/upload', headers={'X-User': 'alice', 'Idempotency-Key': key},
                         data={'company_name': '另一企业', 'report_year': '2024', 'years': '2024'},
                         files={'file': ('report.pdf', raw, 'application/pdf')})
    assert changed.status_code == 409
    other = upload(client, raw, key, actor='bob')
    assert other.status_code == 200
    assert other.json()['task_id'] != results[0].json()['task_id']
    assert len(app.state.tasks._tasks) == 2
    assert len(list(app.state.artifacts.root.parent.glob('*.pdf'))) == 2


@pytest.mark.parametrize('fields', [
    {'years': '2023,2023'}, {'years': '2022,2023,2024'}, {'years': '2025'},
    {'years': 'garbage'}, {'company_name': ''}, {'report_year': 'True'}, {'owner': 'bob'},
])
def test_metadata_rejection_leaves_no_task(uploaded_app, fields):
    app, client = uploaded_app
    data = dict(company_name='合成企业', report_year='2024', years='2023,2024')
    data.update(fields)
    response = client.post('/reports/upload', headers={'X-User': 'alice', 'Idempotency-Key': str(uuid4())},
                           data=data, files={'file': ('r.pdf', pdf_bytes(), 'application/pdf')})
    assert response.status_code == 422
    assert not app.state.tasks._tasks
    assert not list(app.state.artifacts.root.parent.glob('*.pdf'))


@pytest.mark.parametrize('headers', [{}, {'X-Agent-Token': 'fake'}, {'Authorization': 'Bearer fake'}])
def test_upload_requires_user_and_rejects_agent(uploaded_app, headers):
    app, client = uploaded_app
    assert client.post('/reports/upload', headers=headers).status_code in (401, 403)
    assert not app.state.tasks._tasks


def test_corrupt_encrypted_page_and_byte_limits(uploaded_app, monkeypatch):
    app, client = uploaded_app
    assert upload(client, b'not-pdf').status_code == 422
    writer = PdfWriter()
    writer.append_pages_from_reader(PdfReader(io.BytesIO(pdf_bytes())))
    writer.encrypt('synthetic-password')
    encrypted = io.BytesIO(); writer.write(encrypted)
    assert upload(client, encrypted.getvalue()).status_code == 422
    import esg_app.report_upload as module
    monkeypatch.setattr(module, 'MAX_PAGES', 0)
    assert upload(client).status_code == 413
    monkeypatch.setattr(module, 'MAX_PAGES', 300)
    monkeypatch.setattr(module, 'MAX_BYTES', 100)
    assert upload(client).status_code == 413
    monkeypatch.setattr(module, 'MAX_UPLOAD_BODY', 100)
    assert upload(client).status_code == 413
    assert not app.state.tasks._tasks
    assert not list(app.state.artifacts.root.parent.glob('*.pdf'))
    assert not list(app.state.artifacts.root.parent.glob('upload-*'))


def test_scan_is_registered_with_warning_not_fabricated_data(uploaded_app):
    app, client = uploaded_app
    writer = PdfWriter(); writer.add_blank_page(width=200, height=200)
    raw = io.BytesIO(); writer.write(raw)
    response = upload(client, raw.getvalue())
    assert response.status_code == 200
    assert response.json()['data']['issues'][0]['code'] == 'NO_TEXT_LAYER'
    task_id = response.json()['task_id']
    with app.state.tasks.transaction() as db:
        assert read_business(db, task_id)['records'] == []


@pytest.mark.parametrize('user_password', ['', 'synthetic-secret'])
def test_encrypted_trailer_after_first_4096_bytes_is_rejected(uploaded_app, user_password):
    app, client = uploaded_app
    stream = io.BytesIO()
    pdf = canvas.Canvas(stream, pageCompression=0)
    for i in range(300):
        pdf.drawString(30, 700, 'Synthetic long encrypted document ' + str(i))
    pdf.save()
    writer = PdfWriter()
    writer.append_pages_from_reader(PdfReader(io.BytesIO(stream.getvalue())))
    writer.encrypt(user_password, owner_password='synthetic-owner')
    encrypted = io.BytesIO(); writer.write(encrypted)
    raw = encrypted.getvalue()
    assert raw.find(b'/Encrypt') > 4096
    assert PdfReader(io.BytesIO(raw)).is_encrypted
    response = upload(client, raw)
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'ENCRYPTED_PDF'
    assert not app.state.tasks._tasks
    assert not list(app.state.artifacts.root.parent.glob('*.pdf'))


@pytest.mark.parametrize('fail_first', [False, True])
def test_upload_busy_rejects_before_reading_and_releases_slot(uploaded_app, monkeypatch, fail_first):
    import esg_app.report_upload as module
    app, client = uploaded_app
    entered, release = Event(), Event()
    original = module.create_uploaded_task
    def held(*args):
        entered.set()
        assert release.wait(5)
        if fail_first:
            raise RuntimeError('synthetic upload failure')
        return original(*args)
    monkeypatch.setattr(module, 'create_uploaded_task', held)
    def unread():
        raise AssertionError('Busy request body must not be buffered')
        yield b'not read'
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(upload, client)
        try:
            assert entered.wait(5)
            busy = client.post('/reports/upload', headers={'X-User': 'alice'}, content=unread())
            assert busy.status_code == 429
            assert busy.json()['error']['code'] == 'UPLOAD_BUSY'
            assert busy.headers['retry-after'] == '2'
            # Other routes remain available during the upload.
            assert client.get('/health').status_code == 200
        finally:
            release.set()
        assert first.result().status_code == (500 if fail_first else 200)
    monkeypatch.setattr(module, 'create_uploaded_task', original)
    assert upload(client).status_code == 200


def test_upload_rolls_back_file_and_database_on_registration_failure(uploaded_app):
    app, client = uploaded_app
    with app.state.tasks.transaction() as db:
        db.execute("CREATE TRIGGER fail_upload BEFORE INSERT ON tasks BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
    response = upload(client)
    assert response.status_code == 500 and response.json()['error']['code'] == 'INTERNAL_ERROR'
    assert 'synthetic failure' not in response.text
    assert not app.state.tasks._tasks
    with app.state.tasks.transaction() as db:
        assert db.execute('SELECT COUNT(*) FROM reports').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM report_uploads').fetchone()[0] == 0
    assert not list(app.state.artifacts.root.parent.glob('*.pdf'))


def test_public_upload_identity_size_and_zero_model_budget(tmp_path):
    from test_public_gate import ORIGIN, SECRET, headers
    app = create_app(Settings(database_path=str(tmp_path / 'public.sqlite3'), public_mode=True,
                              public_origin=ORIGIN, proxy_secret=SECRET))
    client = TestClient(app, base_url=ORIGIN)
    assert client.request('GET', '/reports/upload', headers=headers(), content=b'x' * 1_100_000).status_code == 413
    assert client.get('/', headers=headers()).status_code == 200
    assert client.get('/reports/new', headers=headers()).status_code == 200
    assert client.post('/reports/upload', headers=headers()).status_code == 403
    good_headers = headers(Origin=ORIGIN, **{'Idempotency-Key': str(uuid4()), 'X-User': 'bob'})
    # Larger than the ordinary 1 MiB limit, still a valid upload request.
    raw = pdf_bytes() + b' ' * 1_100_000
    response = client.post('/reports/upload', headers=good_headers,
                           data={'company_name': '合成企业', 'report_year': '2024', 'years': '2024'},
                           files={'file': ('r.pdf', raw, 'application/pdf')})
    assert response.status_code == 200, response.text
    result = response.json()['data']
    assert app.state.tasks.get(result['task_id']).results['owner'] == 'alice'
    assert client.get(result['task_url'], headers=headers('bob')).status_code == 404
    assert client.get('/api/reports/' + result['report_id'] + '/pdf', headers=headers('bob')).status_code == 404
    assert client.get('/api/reports/' + result['report_id'] + '/pdf', headers=headers()).status_code == 200
    assert client.post('/tasks/' + result['task_id'] + '/agent-runs', headers=headers(Origin=ORIGIN),
                       json={'expected_revision': 0}).status_code == 403


def test_browser_upload_to_domain_tools_to_limited_score(uploaded_app, monkeypatch):
    from esg_app.agent_host import make_agent_starter
    from esg_app.extraction import ExtractionDeps
    from test_metrics import candidate
    app, client = uploaded_app
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'synthetic-unused')
    result = upload(client).json()['data']
    task_id, report_id = result['task_id'], result['report_id']
    model_calls = []
    def model(ctx):
        model_calls.append(True)
        return [candidate(report_id=report_id, raw_unit='tCO2e',
                          evidence_ids=[sorted(ctx['allowed_evidence_ids'])[0]])]
    app.state.extraction_deps = ExtractionDeps(model, 'synthetic', 'synthetic', 'synthetic')
    finished, observed = Event(), {}
    def sdk(settings, prompt, session_id, **kwargs):
        def tool(name, args):
            response = client.post('/agent/tool', headers={'X-Agent-Token': kwargs['token'],
                                   'Idempotency-Key': str(uuid4())}, json={'tool': name, 'arguments': args})
            observed['last_tool'] = (name, response.text)
            assert response.status_code == 200, response.text
            return response.json()
        tool('get_task_results', {})
        tool('get_rulebook', {})
        parsed = tool('parse_report', {'expected_revision': 0})
        extracted = tool('extract_metrics', dict(expected_revision=parsed['revision'],
                         metric_ids=[f'E0{i}' for i in range(1, 7)], years=[2023, 2024]))
        checks = [dict(check_id=c['check_id'], rule_version='disclosure-v0.1', status='unknown', evidence_ids=[], reason='资料不足',
                       missing_information=['待补核查证据'], suggestion='请核对报告原文', target_key=None)
                  for c in app.state.rulebook['checks']]
        saved = tool('save_check_proposals', dict(expected_revision=extracted['revision'], checks=checks))
        observed['score'] = tool('calculate_score', {})['data']
        observed['exports'] = tool('export_analysis', {'expected_revision': saved['revision']})['data']['artifacts']
        tool('get_task_results', {})
        return SimpleNamespace(finish_reason='completed', final_response='合成整链结果：资料不足，最终分为空。')
    starter = make_agent_starter(app, sdk)
    def run(*args):
        try:
            return starter(*args)
        finally:
            finished.set()
    app.state.agent_starter = run
    start = client.post(f'/tasks/{task_id}/agent-runs', headers={'X-User': 'alice'},
                        json={'expected_revision': 0})
    assert start.status_code == 200 and finished.wait(10)
    run = app.state.runs.get(start.json()['data']['run_id'])
    assert run.status.value == 'waiting_review', (run.error, observed)
    assert model_calls == [True]
    assert observed['score']['final_score'] is None
    assert observed['score']['coverage'] == '0'
    assert len(app.state.records.list_by_task(task_id)) == 12
    assert any(r['status'] == 'unknown' and r['value'] is None for r in app.state.records.list_by_task(task_id))
    html = client.get(result['task_url'], headers={'X-User': 'alice'})
    assert '证据覆盖率' in html.text and '资料不足' in html.text
    assert 'exported' in html.text
    for artifact in observed['exports']:
        downloaded = client.get(artifact['download_url'], headers={'X-User': 'alice'})
        assert downloaded.status_code == 200
        assert client.get(artifact['download_url'], headers={'X-User': 'bob'}).status_code == 404
        if artifact['format'] == 'json':
            assert downloaded.json()['score']['final_score'] is None
