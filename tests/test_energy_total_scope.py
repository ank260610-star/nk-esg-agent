"""An energy component must never be presented as the E04 total."""
import pytest
from esg_app.model_extractor import DeepSeekExtractor, grounded
from esg_app.retrieval import Evidence
from test_metrics import candidate
from test_model_extractor import response


def energy(value='100', **kw):
    return candidate(metric_id='E04', report_id='r1', value=value, raw_unit='MWh', evidence_ids=['ev1'], **kw)


@pytest.mark.parametrize('text,label,accepted', [
    ('能源耗量 间接能源（不可再生） 2024 100 MWh', '间接能源（不可再生）', False),
    ('能源总耗量\n间接能源（不可再生） 2024 100 MWh', None, False),
    ('能源总耗量 2024 900 MWh\n间接能源 2024 100 MWh', None, False),
    ('间接能源消耗总量 2024 100 MWh', '间接能源消耗总量', False),
    ('可再生能源总耗量 2024 100 MWh', None, False),
    ('能源消耗强度 2024 100 MWh', None, False),
    ('能源总耗量强度 2024 100 MWh', None, False),
    ('能源总耗量 2024 100 MWh', '能源总耗量', True),
    ('能源消耗总量 2024 100 MWh', None, True),
    ('本集团综合能源消费量 2024 100 MWh', None, True),
    ('Total energy consumption 2024 100 MWh', None, True),
    ('Total indirect energy consumption 2024 100 MWh', None, False),
    ('能源总耗量\n间接能源 2024 100 MWh', '间接能源', False),
    ('2024 100 MWh', '能源总耗量', True),
    ('能源总耗量 2024 900 MWh；间接能源 2024 100 MWh', None, False),
])
def test_total_identity_belongs_to_the_value_row(text, label, accepted):
    ev=Evidence('ev1','r1',1,None,'table',text,row_label=label,column_year=2024)
    assert grounded(energy(), {'ev1':ev.to_dict()}) is accepted


def test_adapter_downgrades_component_and_preserves_usage_and_evidence(monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-key')
    ev=Evidence('ev1','r1',1,None,'table','能源耗量 间接能源（不可再生）2024 100 MWh',row_label='间接能源（不可再生）',column_year=2024)
    model=DeepSeekExtractor(lambda _: [ev],'deepseek-flash',transport=lambda *_:response([energy()]))
    result=model(dict(task_id='t',metric_ids=['E04'],years=[2024],allowed_evidence_ids=['ev1']))
    c=result[0]
    assert c['status']=='unknown' and c['value'] is None and c['raw_value'] is None
    assert c['evidence_ids']==['ev1'] and '总量' in c['extraction_note']
    assert any(i['code']=='MODEL_SCOPE_UNVERIFIED' for i in result.issues)
    assert result.usage['model_calls']==1 and result.usage['input_tokens']==123


def test_heading_or_note_from_another_evidence_cannot_certify_component():
    evs={'ev1':dict(text='间接能源 2024 100 MWh',row_label='间接能源',report_id='r1',column_year=2024),
         'ev2':dict(text='能源总耗量见附表',row_label=None,report_id='r1',column_year=None)}
    c=energy();c['evidence_ids'].append('ev2')
    assert not grounded(c,evs)


def test_manual_confirmation_also_requires_a_total_row():
    from esg_app.metric_review import _evidence_supports
    c=energy();c['evidence_ids']=['other']  # the user may select a new supporting source
    component=Evidence('ev1','r1',1,None,'table','间接能源 2024 100 MWh',row_label='间接能源',column_year=2024)
    total=Evidence('ev1','r1',1,None,'table','能源总耗量 2024 100 MWh',row_label='能源总耗量',column_year=2024)
    assert not _evidence_supports(component,c)
    assert _evidence_supports(total,c)


def test_zero_total_remains_extracted_and_other_metrics_are_unchanged():
    ev={'ev1':dict(text='能源总耗量 2024 0 MWh',row_label='能源总耗量',report_id='r1',column_year=2024)}
    assert grounded(energy('0'),ev)
    c=candidate(report_id='r1',value='100',raw_unit='tCO2e',evidence_ids=['ev1'])
    assert grounded(c,{'ev1':dict(text='范围1+2 100 tCO2e')})


def test_review_endpoint_rejects_component_confirmation_but_allows_unknown_repair(tmp_path):
    from test_metric_review import setup, seed, review
    from test_comparison import rec
    from esg_app.parse_repository import read_business
    app, client=setup(tmp_path)
    app.state.evidence.items=[Evidence('ev1','r1',1,None,'table','间接能源（不可再生）2024 100 MWh',row_label='间接能源（不可再生）',column_year=2024)]
    app.state.evidence.by_id={e.evidence_id:e for e in app.state.evidence.items}
    record=rec(metric_id='E04',year=2024,value='100',unit='MWh',report_id='r1',task_id='t1',evidence_ids=['ev1'])
    seed(app,record)
    body=dict(action='confirm',record_id=record['record_id'],expected_revision=3,reason='核对原行口径',evidence_ids=['ev1'])
    assert review(client,body).status_code==400
    assert app.state.tasks.get('t1').revision==3
    body.update(action='correct',correction=dict(status='unknown',raw_value=None,value=None,conversion_rule=None,denominator=None,extraction_note='当前只有能源分项，未核实总量'))
    saved=review(client,body)
    assert saved.status_code==200,saved.text
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t1')
    current=[r for r in state['records'] if r['is_current']]
    assert len(current)==1 and current[0]['status']=='unknown' and current[0]['value'] is None
    assert not next(r for r in state['records'] if r['record_id']==record['record_id'])['is_current']
    assert len(state['metric_review_events'])==1
