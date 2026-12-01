"""SSR/browser contract checks, with no live provider calls."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend/src"))
from test_web import build_client
from esg_app.web_presentation import evidence_view, present, percent
from esg_app.retrieval import Evidence


def test_business_page_does_not_load_demo_or_agent_routes():
    client = build_client()
    html = client.get("/?task_id=task_web").text
    assert "/static/js/business.js" in html
    assert "demo-data" not in html
    assert "/agent/tool" not in html
    assert "tok_web" not in html
    assert 'data-revision="7"' in html
    assert 'data-operation="review"' in html
    assert 'data-draft="check-C01"' in html
    assert "运行宿主未配置" in html
    assert client.get("/api/tasks/task_web/results").status_code == 403
    assert client.get("/").headers["cache-control"] == "no-store"


def test_no_task_does_not_fallback_to_mock():
    from esg_app.main import create_app
    from esg_app.config import Settings
    from fastapi.testclient import TestClient

    html = TestClient(create_app(Settings())).get("/").text
    assert "当前没有任务" in html
    assert "比亚迪" not in html
    assert "data-operation=" not in html


def test_workbench_embeds_shared_upload_form_with_standalone_fallback():
    client = build_client()
    html = client.get('/?task_id=task_web').text
    assert 'href="/reports/new" data-upload-open' in html
    assert 'aria-controls="upload-dialog"' in html
    assert 'id="upload-dialog" class="upload-dialog" aria-labelledby="upload-heading"' in html
    assert html.count('id="report-upload"') == 1
    assert 'report-upload.js?v=dialog-1' in html
    assert '关闭面板会保留本次已填写内容' in html
    standalone = client.get('/reports/new').text
    for field in ['company_name', 'report_year', 'years', 'file']:
        assert f'name="{field}"' in html and f'name="{field}"' in standalone
    assert 'action="/reports/upload"' in html and 'action="/reports/upload"' in standalone
    client.app.state.offline_fixture = True
    assert '当前为离线界面验收环境' in client.get('/reports/new').text
    assert '离线测试夹具 · 非真实分析' in client.get('/?task_id=task_web').text


def test_review_groups_use_human_completion_and_plain_titles(tmp_path):
    from test_review_dispositions import setup, submit
    from esg_app.parse_repository import read_business, save_business
    from esg_app.web_presentation import CHECK_NAMES
    import re

    app, client = setup(tmp_path)
    assert set(CHECK_NAMES) == {c['check_id'] for c in app.state.rulebook['checks']}
    assert submit(client).status_code == 200
    response = client.get('/?task_id=t')
    groups = response.context['review_groups']
    # Audited lack of public evidence completes review, but stays unknown.
    assert next(c for c in groups['completed'] if c['check_id'] == 'C01')['status'] == 'unknown'
    # A target without explicit user selection must still await review.
    assert 'T01' in {c['check_id'] for c in groups['pending']}
    assert response.text.index('data-review-group="pending"') < response.text.index('data-review-group="completed"')
    assert '<details class="review-group" data-review-group="pending">' in response.text
    assert '<details class="review-group" data-review-group="completed">' in response.text
    summaries = re.findall(r'<details class="check-card"><summary[^>]*>(.*?)</summary>', response.text, re.S)
    assert any('运营碳排放总量与强度' in s for s in summaries)
    assert all('C01' not in s and 'E01' not in s for s in summaries)
    assert '规则编号：C01' in response.text and '已核查 · 资料不足' in response.text
    # Changed evidence/assessment reopens the review rather than hiding it as done.
    with app.state.tasks.transaction() as db:
        state = read_business(db, 't')
        state['checks'][0]['reason'] = '原结论已变更，需重新核对'
        state['checks'][1]['is_current'] = False
        save_business(db, 't', state)
    groups = client.get('/?task_id=t').context['review_groups']
    assert {'C01', 'C02'} <= {c['check_id'] for c in groups['pending']}


def test_explicit_reopen_moves_review_back_to_pending(tmp_path):
    from test_review_dispositions import setup, submit
    app, client = setup(tmp_path)
    assert submit(client).status_code == 200
    assert submit(client, expected_revision=1, decision='reopen', reason='有新材料，重新核查').status_code == 200
    groups = client.get('/?task_id=t').context['review_groups']
    assert 'C01' in {c['check_id'] for c in groups['pending']}
    assert 'C01' not in {c['check_id'] for c in groups['completed']}


def test_zero_empty_null_and_precision_remain_distinct():
    assert present("0") == "0"
    assert present("0.1300") == "0.1300"
    assert present("") == "空字符串"
    assert present(None) == "未提供"
    assert percent("0") == "0.00%"
    assert percent(None) == "未定"
    assert percent("0.125") == "12.50%"
    client = build_client()
    for c in client.app.state.checks["task_web"]:
        c.update(status="not_met", reason="已人工核对不满足")
    html = client.get("/?task_id=task_web").text
    assert "最终分" in html
    assert "参考分</dt><dd>0.00</dd>" in html


def test_evidence_uses_bound_report_not_untrusted_viewer_url():
    ev = Evidence(
        "evil",
        "rpt_1",
        127,
        None,
        "footnote",
        "<img src=x onerror=alert(1)>",
        viewer_url="javascript:alert(1)",
    )
    assert evidence_view(ev)["viewer_url"] == "/api/reports/rpt_1/pdf#page=127"
    ev.pdf_page = 0
    assert evidence_view(ev)["viewer_url"] is None
    ev.pdf_page = 1
    ev.report_id = "../secret"
    assert evidence_view(ev)["viewer_url"] is None
    client = build_client()
    client.app.state.evidence.add(
        Evidence(
            "evil",
            "rpt_1",
            127,
            None,
            "text",
            "<img src=x onerror=alert(1)>",
            viewer_url="https://evil.example/",
        )
    )
    html = client.get("/?task_id=task_web").text
    assert "https://evil.example/" not in html
    assert "&lt;img" in html and "<img src=x" not in html


def test_review_conflict_preserves_server_state_and_refreshes_versions():
    client = build_client()
    client.get("/")
    body = {
        "check_id": "C01",
        "new_status": "unknown",
        "reason": "核对原文后仍缺证据",
        "expected_revision": 7,
    }
    assert client.post("/tasks/task_web/review", json=body).json()["revision"] == 8
    assert client.post("/tasks/task_web/review", json=body).status_code == 409
    html = client.get("/?task_id=task_web").text
    assert 'data-revision="8"' in html
    assert 'name="expected_revision" value="7"' not in html
    assert "指标确认接口尚未提供" not in html


def test_metric_form_save_refresh_audit_and_conflict(tmp_path):
    from test_metric_review import setup, seed, unknown_record, correction_body
    from uuid import uuid4
    app, client = setup(tmp_path)
    seed(app, unknown_record())
    html = client.get('/?task_id=t1').text
    assert 'data-operation="metric"' in html
    assert 'name="c_value"' in html and 'name="null_value"' in html
    assert 'value="ev1" selected' in html
    assert 'data-audit-events' in html
    body = correction_body()
    key = str(uuid4())
    response = client.post('/tasks/t1/metric-reviews', json=body, headers={'Idempotency-Key':key})
    assert response.status_code == 200, response.text
    html = client.get('/?task_id=t1').text
    assert 'data-revision="4"' in html
    new_id = response.json()['data']['record']['record_id']
    assert f'data-draft="metric-{new_id}"' in html
    assert 'data-draft="metric-r_E02_2024"' not in html
    assert '0.1300' in html
    events = client.get('/tasks/t1/metric-reviews').json()['data']['events']
    assert events[0]['after']['value'] == '0.1300'
    assert client.post('/tasks/t1/metric-reviews', json=body, headers={'Idempotency-Key':str(uuid4())}).status_code == 409
    assert client.post('/tasks/t1/metric-reviews', json=body, headers={'Idempotency-Key':key}).json() == response.json()
    assert all(not a['is_current'] for a in app.state.artifacts.list_for_task('t1'))


def test_status_and_answers_are_persisted_not_simulated():
    client = build_client()
    runs = client.app.state.runs
    run = runs.start("task_web", "private-session-not-for-browser")
    runs.fail(run.run_id, "<script>not executable</script>")
    html = client.get("/?task_id=task_web").text
    assert "运行失败" in html
    assert "&lt;script&gt;not executable" in html
    assert "private-session-not-for-browser" not in html
    assert 'data-run-status="failed"' in html


def test_final_zero_is_rendered_as_zero(monkeypatch):
    import esg_app.main as main

    client = build_client()
    monkeypatch.setattr(
        main,
        "do_score",
        lambda *args: dict(
            coverage="1",
            reference_score="0",
            lower_bound="0",
            upper_bound="0",
            final_score="0",
            label="final_score",
        ),
    )
    html = client.get("/?task_id=task_web").text
    assert "最终分</dt><dd>0.00</dd>" in html
    assert "证据覆盖率</dt><dd>100.00%</dd>" in html


def test_download_sets_attachment_filename_and_revision():
    client = build_client()
    client.get("/")
    result = client.post(
        "/tasks/task_web/exports", json={"expected_revision": 7}
    ).json()
    for artifact in result["data"]["artifacts"]:
        response = client.get(artifact["download_url"])
        assert response.status_code == 200
        assert response.headers["content-disposition"].startswith(
            "attachment; filename*=UTF-8"
        )
        assert response.headers["x-artifact-revision"] == "7"
        assert response.headers["x-artifact-current"] == "true"
