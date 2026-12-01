"""The home route never implicitly selects existing business data."""
from test_web import build_client
from test_public_gate import secured, headers


def test_home_is_upload_first_even_with_an_existing_task():
    client = build_client()
    before = client.app.state.tasks.get('task_web').revision
    response = client.get('/')
    assert response.status_code == 200
    assert '上传报告，开始分析' in response.text
    assert 'data-task-id=""' in response.text
    assert '<details class="task-history">' in response.text
    assert 'href="/?task_id=task_web"' in response.text
    assert 'id="run-controls"' not in response.text
    assert 'id="metrics-tab"' not in response.text
    assert client.app.state.tasks.get('task_web').revision == before
    assert 'data-task-id="task_web"' in client.get('/?task_id=task_web').text


def test_home_only_lists_owned_history_and_new_user_starts_empty(secured):
    _, client = secured
    response = client.get('/', headers=headers())
    assert '上传报告，开始分析' in response.text and 'data-task-id=""' in response.text
    assert 'alice_task' in response.text
    assert 'bob_task' not in response.text and 'unowned' not in response.text
    response = client.get('/', headers=headers('new_reviewer'))
    assert '当前没有任务' in response.text and 'task-history' not in response.text
    assert 'alice_task' not in response.text and 'bob_task' not in response.text
    assert client.get('/?task_id=bob_task', headers=headers()).status_code == 404
