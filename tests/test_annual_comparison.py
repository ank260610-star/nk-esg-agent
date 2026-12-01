"""Multi-report annual views: synthetic data, no model or financial claims."""
import json
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from esg_app.annual_comparison import annual_comparison
from esg_app.config import Settings
from esg_app.main import create_app
from esg_app.parse_repository import read_business, save_business
from esg_app.retrieval import Evidence
from test_metrics import candidate
from test_report_upload import pdf_bytes


@pytest.fixture
def app(tmp_path):
    return create_app(Settings(database_path=str(tmp_path/'comparison.sqlite3')))


def add_report(app,tmp_path,tid,year,value='100.00',unit='t',owner='alice',company='same_company',confirmed=False,status='extracted',metric='E06',boundary=None):
    metadata = json.loads((Path(__file__).parents[1]/'contracts/examples/get_task_results.success.json').read_text())['data']
    rid,eid = 'report_'+tid,'evidence_'+tid
    metadata['task'].update(task_id=tid,company_id=company,report_ids=[rid],selected_years=[year],revision=0)
    report=deepcopy(metadata['reports'][0]);report.update(report_id=rid,company_id=company,company_name=company,report_year=year,sha256='a'*64)
    metadata.update(owner=owner,reports=[report])
    app.state.tasks.register_task(tid,0,metadata)
    path=tmp_path/(rid+'.pdf');path.write_bytes(pdf_bytes());app.state.tasks.register_report_path(rid,path)
    app.state.evidence.items.append(Evidence(eid,rid,1,None,'table',f'{year} 总耗水量 {value} {unit}',column_year=year))
    r=candidate(metric_id=metric,year=year,report_id=rid,evidence_ids=[eid])
    r.update(record_id='record_'+tid,task_id=tid,metric_year=year,value=value,raw_value=value,raw_unit=unit,canonical_unit=unit,
             status=status,review_state='confirmed' if confirmed else 'unreviewed',revision=0,is_current=True,boundary_key=boundary)
    with app.state.tasks.transaction() as db:
        state=read_business(db,tid);state['records']=[r];save_business(db,tid,state)
    return r


def water(view):return next(row for row in view['rows'] if row['metric_id']=='E06')


def test_three_report_years_form_one_table_without_changing_business_state(app,tmp_path):
    for year in (2022,2023,2024):add_report(app,tmp_path,'t'+str(year),year,str(year)+'.00',confirmed=year==2022)
    with app.state.tasks.transaction() as db:
        before=list(db.execute('SELECT task_id,data FROM business_state ORDER BY task_id'))
    result=annual_comparison(app,'alice','t2024')
    assert result['years']==[2022,2023,2024] and len(result['rows'])==6
    assert [c['entries'][0]['value'] for c in water(result)['cells']]==['2022.00','2023.00','2024.00']
    chart=result['charts'][0]
    assert [bar['confirmed'] for bar in chart['bars']]==[True,False,False]
    with app.state.tasks.transaction() as db:
        assert list(db.execute('SELECT task_id,data FROM business_state ORDER BY task_id'))==before
    page=TestClient(app).get('/?task_id=t2024&panel=annual-comparison',headers={'X-User':'alice'})
    assert page.status_code==200
    assert 'data-initial-panel="annual-comparison"' in page.text and '<svg width=' in page.text
    for year in (2022,2023,2024):
        assert f'{year}年' in page.text
        assert f'/api/reports/report_t{year}/pdf#page=1' in page.text
        assert TestClient(app).get(f'/api/reports/report_t{year}/pdf',headers={'X-User':'alice'}).status_code==200


def test_owner_and_company_scope_and_explicit_selection(app,tmp_path):
    add_report(app,tmp_path,'own',2024)
    add_report(app,tmp_path,'older',2023)
    add_report(app,tmp_path,'foreign',2022,owner='bob')
    add_report(app,tmp_path,'other_company',2021,company='another_company')
    result=annual_comparison(app,'alice','own',['older'])
    assert result['selected_ids']==['older'] and result['years']==[2023]
    assert {s['task_id'] for s in result['available']}=={'own','older'}
    assert annual_comparison(app,'bob','own')['available']==[]
    for ids in (['foreign'],['other_company'],['missing'],['own','own'],['own']*21):
        with pytest.raises(ValueError):annual_comparison(app,'alice','own',ids)
    page=TestClient(app).get('/?task_id=own&compare_selection=1&compare_task=foreign',headers={'X-User':'alice'})
    assert page.status_code==400 and 'another_company' not in page.text
    assert annual_comparison(app,'alice','own',[])['years']==[]


def test_unknown_and_real_zero_are_distinct_in_table_and_graph(app,tmp_path):
    add_report(app,tmp_path,'zero',2023,'0.00')
    add_report(app,tmp_path,'missing',2024,None,status='unknown')
    result=annual_comparison(app,'alice','zero')
    bars=result['charts'][0]['bars']
    assert bars[0]['zero'] and bars[0]['height']==0 and not bars[0]['missing']
    assert bars[1]['missing'] and 'height' not in bars[1]
    assert water(result)['cells'][1]['entries'][0]['value'] is None


def test_conflicting_same_year_values_are_preserved_and_not_plotted(app,tmp_path):
    add_report(app,tmp_path,'old_release',2024,'100.00')
    add_report(app,tmp_path,'restatement',2024,'120.00')
    result=annual_comparison(app,'alice','old_release')
    cell=water(result)['cells'][0]
    assert cell['conflict'] and {r['value'] for r in cell['entries']}=={'100.00','120.00'}
    assert cell['point'] is None and result['charts']==[]


def test_equal_values_keep_both_sources_and_require_all_reviews(app,tmp_path):
    add_report(app,tmp_path,'first',2024,'100.00',unit='吨',confirmed=True)
    add_report(app,tmp_path,'second',2024,'100.0',unit='t')
    cell=water(annual_comparison(app,'alice','first'))['cells'][0]
    assert not cell['conflict'] and len(cell['entries'])==2
    assert cell['point']['number']==100 and not cell['point']['confirmed']


def test_units_and_boundaries_are_not_silently_combined(app,tmp_path):
    add_report(app,tmp_path,'mass',2023,'100',unit='t')
    add_report(app,tmp_path,'volume',2024,'100',unit='m3')
    result=annual_comparison(app,'alice','mass')
    assert {c['unit'] for c in result['charts']}=={'t','m3'}
    assert all(sum(not b['missing'] for b in c['bars'])==1 for c in result['charts'])
    add_report(app,tmp_path,'boundary_change',2023,'100',unit='t',boundary='only_domestic')
    assert water(annual_comparison(app,'alice','mass'))['cells'][0]['conflict']


def test_pending_or_unusable_records_are_retained_but_not_charted(app,tmp_path):
    r=add_report(app,tmp_path,'pending',2024)
    with app.state.tasks.transaction() as db:
        state=read_business(db,'pending')
        state['review_dispositions']=[dict(target_type='metric',target_id=r['record_id'],decision='reopen')]
        save_business(db,'pending',state)
    result=annual_comparison(app,'alice','pending')
    assert water(result)['cells'][0]['entries'][0]['review_label']=='资料不足／限制未解除'
    assert result['charts']==[]
    add_report(app,tmp_path,'unusable',2023)
    with app.state.tasks.transaction() as db:
        state=read_business(db,'unusable');state['records'][0]['usable_for_scoring']=False;save_business(db,'unusable',state)
    assert annual_comparison(app,'alice','unusable',['unusable'])['charts']==[]


def test_wrong_year_or_foreign_evidence_does_not_produce_a_bar(app,tmp_path):
    add_report(app,tmp_path,'t',2024)
    app.state.evidence.items[0].column_year=2023
    assert annual_comparison(app,'alice','t')['charts']==[]
    with app.state.tasks.transaction() as db:
        state=read_business(db,'t');state['records'][0]['evidence_ids']=['unavailable'];save_business(db,'t',state)
    assert annual_comparison(app,'alice','t')['charts']==[]


def test_chart_handles_negative_values_and_escapes_source_text(app,tmp_path):
    add_report(app,tmp_path,'negative',2023,'-10.00')
    add_report(app,tmp_path,'positive',2024,'20.00',unit='t<script>alert(42)</script>')
    view=annual_comparison(app,'alice','negative')
    assert all(bar['height']>=0 for chart in view['charts'] for bar in chart['bars'] if not bar['missing'])
    page=TestClient(app).get('/?task_id=negative',headers={'X-User':'alice'})
    assert page.status_code==200 and '<script>alert(42)</script>' not in page.text
    assert '&lt;script&gt;alert(42)&lt;/script&gt;' in page.text


def test_unbound_parse_payload_is_excluded_before_reading_its_evidence(app,tmp_path):
    add_report(app,tmp_path,'own',2024)
    with app.state.tasks.transaction() as db:
        db.execute('INSERT INTO task_parses VALUES(?,?,?,?,?,?)',('own','foreign_report','b'*64,'v','{}',
                   json.dumps([dict(report_id='foreign_report',evidence_id='foreign',text='not owned')])) )
    view=annual_comparison(app,'alice','own')
    assert len(view['charts'])==1
    assert water(view)['cells'][0]['entries'][0]['report_id']=='report_own'
