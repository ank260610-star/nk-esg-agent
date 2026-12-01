"""Direct initial export never impersonates human confirmation."""
import csv
import io
from uuid import uuid4
from esg_app.parse_repository import read_business,save_business
from test_review_dispositions import setup


def test_default_flow_is_results_and_export_with_collapsed_optional_review(tmp_path):
    app,c=setup(tmp_path)
    html=c.get('/?task_id=t').text
    assert '<section class="result-summary"' in html
    assert '导出当前结果' in html
    assert '<details class="next-step-card optional-review"' in html
    assert '<details class="next-step-card optional-review" open' not in html
    assert '<summary>核对与修正（可选）</summary>' in html
    assert '<details class="review-section optional-review"' in html
    assert '未确认内容仅作初步参考' in html
    css=c.get('/static/business.css').text
    assert '.analysis:not(:has(.next-step-card[open])) .metric-editor' in css


def test_unreviewed_export_retains_flags_and_does_not_start_model(tmp_path):
    app,c=setup(tmp_path);calls=[]
    app.state.agent_starter=lambda *args:calls.append(args)
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t')
        for item in state['records']+state['checks']:item['review_state']='unreviewed';item['origin']='model'
        save_business(db,'t',state)
    response=c.post('/tasks/t/exports',headers={'X-User':'reviewer','Idempotency-Key':str(uuid4())},json={'expected_revision':0})
    assert response.status_code==200,response.text
    for artifact in response.json()['data']['artifacts']:
        content=c.get(artifact['download_url'],headers={'X-User':'reviewer'})
        if artifact['format']=='json':assert all(r['review_state']=='unreviewed' for r in content.json()['metrics'])
        elif artifact['format']=='csv':assert all(r['review_state']=='unreviewed' for r in csv.DictReader(io.StringIO(content.text)))
        else:assert '未经人工确认的内容仅作初步结果' in content.text
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t')
        assert all(r['review_state']=='unreviewed' for r in state['records']+state['checks'])
    assert app.state.tasks.get('t').revision==0 and not calls
