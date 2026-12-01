"""Review guidance follows human completion and task version, not model prose."""

from esg_app.parse_repository import read_business, save_business
from esg_app.review_dispositions import target_fingerprint
from test_review_dispositions import setup


def page(client):return client.get('/?task_id=t')


def mark_unknown_reviewed(state,item,kind):
    item.update(status='unknown',review_state='unreviewed')
    state.setdefault('review_dispositions',[]).append(dict(target_type=kind,target_id=item['record_id' if kind=='metric' else 'check_id'],
        decision='insufficient_evidence',reason='已核对原件仍不足',search_scope='本任务原件',missing_material='内部资料',limitations='不用于确定结论',
        fingerprint=target_fingerprint(item),actor='reviewer',at='2026-12-01',revision=0,evidence_ids=item['evidence_ids']))


def finish_reviews(app):
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t')
        for c in state['checks']:
            if c['check_id'].startswith('T'):mark_unknown_reviewed(state,c,'check')
        save_business(db,'t',state)


def test_single_metric_review_entry_and_no_second_confirm(tmp_path):
    import re
    app,c=setup(tmp_path)
    html=page(c).text
    assert '人工核查处置（不改原始数值）' not in html
    cards=re.findall(r'<article class="metric-card".*?</article>',html,re.S)
    assert len(cards)==12
    for card in cards:
        assert card.count('class="metric-editor"')==1
        assert '<summary>复核此指标</summary>' in card
        assert card.index('class="metric-editor"') < card.index('data-operation="metric"') < card.index('data-operation="disposition"')
        decisions=re.search(r'<select name="decision">(.*?)</select>',card,re.S).group(1)
        assert re.findall(r'value="(.*?)"',decisions)==['insufficient_evidence','reopen','resolve']
    assert '原文一致' in html and '提取有误' in html and '资料不足' in html


def test_next_metric_then_checks_and_direct_target(tmp_path):
    app,c=setup(tmp_path)
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t');state['records'][0]['review_state']='unreviewed';save_business(db,'t',state)
    response=page(c);flow=response.context['review_workflow']
    assert flow['stage']=='metrics' and flow['metrics']['pending']==1
    assert flow['primary']['target']=='metric-review-m1_2023'
    assert flow['primary']['panel']=='metrics'
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t');state['records'][0]['review_state']='confirmed';save_business(db,'t',state)
    response=page(c)
    assert response.context['review_workflow']['stage']=='checks'
    assert response.context['review_workflow']['primary']['target']=='check-review-T01'


def test_audited_unknown_is_handled_but_stale_limitation_reopens(tmp_path):
    app,c=setup(tmp_path);finish_reviews(app)
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t');mark_unknown_reviewed(state,state['records'][0],'metric');save_business(db,'t',state)
    # The metric limitation invalidates dependent check conclusions too.
    assert page(c).context['review_workflow']['stage']=='checks'
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t')
        for check in state['checks']:mark_unknown_reviewed(state,check,'check')
        save_business(db,'t',state)
    flow=page(c).context['review_workflow']
    assert flow['stage']=='export' and flow['metrics']['pending']==0 and flow['has_limitations']
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t');state['records'][0]['extraction_note']='证据发生变化';save_business(db,'t',state)
    flow=page(c).context['review_workflow']
    assert flow['stage']=='metrics' and flow['metrics']['pending']==1


def test_missing_outputs_and_versions_do_not_claim_complete(tmp_path):
    app,c=setup(tmp_path);finish_reviews(app)
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t');state['records'].pop();save_business(db,'t',state)
    flow=page(c).context['review_workflow']
    assert flow['stage']=='incomplete' and flow['metrics']['missing']==1
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t');state['checks'].pop();save_business(db,'t',state)
    flow=page(c).context['review_workflow']
    assert flow['checks']['missing']==1 and flow['stage']!='export'


def test_active_budget_and_target_choice_take_precedence(tmp_path):
    from esg_app.review_workflow import build_review_workflow
    app,c=setup(tmp_path)
    run=app.state.runs.create_queued('t','synthetic')
    assert page(c).context['review_workflow']['stage']=='running'
    from esg_app.run_jobs import RunStatus
    run.status=RunStatus.WAITING_BUDGET;app.state.runs.save(run)
    assert page(c).context['review_workflow']['stage']=='budget'
    state=dict(records=[],checks=[dict(check_id='T01',status='unknown',review_state='unreviewed',is_current=True)],review_dispositions=[])
    flow=build_review_workflow(state,[],state['checks'],dict(selected_years=[]),[],None,True,[{'candidate_id':'target'}])
    assert flow['stage']=='target' and flow['primary']['target']=='target-selection'


def test_stale_check_can_record_insufficient_evidence_once_without_confirmation(tmp_path):
    from uuid import uuid4
    app,c=setup(tmp_path);finish_reviews(app)
    response=c.post('/tasks/t/metric-reviews',headers={'X-User':'reviewer','Idempotency-Key':str(uuid4())},
        json=dict(action='confirm',record_id='m1_2023',expected_revision=0,reason='合成原文一致',evidence_ids=['ev1']))
    assert response.status_code==200,response.text
    body=dict(expected_revision=1,target_type='check',target_id='C01',decision='insufficient_evidence',
              reason='新指标核对后仍缺分母依据',search_scope='本任务报告第127页',missing_material='强度分母原文',limitations='无法确认此项满足')
    response=c.post('/tasks/t/review-dispositions',headers={'X-User':'reviewer'},json=body)
    assert response.status_code==200,response.text
    assert response.json()['revision']==2
    assert response.json()['data']['previous_target']['is_current'] is False
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t');check=next(x for x in state['checks'] if x['check_id']=='C01')
        assert check['is_current'] and check['status']=='unknown' and check['review_state']=='unreviewed'
    flow=page(c).context['review_workflow']
    assert flow['checks']['pending']==3
    assert '资料不足' in page(c).text


def test_stale_check_does_not_bypass_evidence_or_known_confirmation_gate(tmp_path):
    app,c=setup(tmp_path)
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t');state['checks'][0]['is_current']=False;save_business(db,'t',state)
    body=dict(expected_revision=0,target_type='check',target_id='C01',reason='本项证据待核对')
    assert c.post('/tasks/t/review-dispositions',headers={'X-User':'reviewer'},json={**body,'decision':'confirm'}).status_code==404
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t');state['checks'][0]['evidence_ids']=['foreign'];save_business(db,'t',state)
    response=c.post('/tasks/t/review-dispositions',headers={'X-User':'reviewer'},json={**body,'decision':'insufficient_evidence',
        'search_scope':'本任务原件','missing_material':'缺失原件证据','limitations':'不能据此判定'})
    assert response.status_code==422 and app.state.tasks.get('t').revision==0
    with app.state.tasks.transaction() as db:
        assert read_business(db,'t')['checks'][0]['is_current'] is False
