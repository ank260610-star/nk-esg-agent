"""Research conclusions must retain evidence, uncertainty and revision boundaries."""
from copy import deepcopy
import json

import pytest

from esg_app.comparison import compare_records
from esg_app.financial_insights import build_financial_insights
from esg_app.exports import ArtifactStore, build_export_bundle
from test_comparison import rec


def inputs(metric="E01", old="100", new="80", years=(2023, 2024)):
    unit = {"E02": "tCO2e/万元营收", "E04": "MWh", "E05": "m3", "E06": "m3"}.get(metric, "tCO2e")
    records = [rec(metric_id=metric, year=y, value=v, unit=unit) for y, v in zip(years, (old, new))]
    if metric == "E02":
        for r in records:
            r['denominator'] = dict(kind='revenue', currency='CNY', scale='1', unit='万元营收')
    if metric == "E03":
        for r in records:
            r['scope3_categories'] = ['采购商品和服务']
    comparisons = [compare_records(*records)]
    evidence = [dict(evidence_id=r['evidence_ids'][0], report_id=r['report_id'],
                     column_year=r['metric_year'], pdf_page=1) for r in records]
    return dict(records=records, comparisons=comparisons, checks=[], evidence=evidence, revision=7)


def test_declining_intensity_and_growing_total_are_distinguished():
    data = inputs(old="100", new="120")
    intensity = inputs("E02")
    for key in ('records', 'comparisons', 'evidence'):
        data[key] += intensity[key]
    result = build_financial_insights(**data)
    assert result['performance']['label'] == '已核对碳指标表现分化'
    assert result['transition_potential']['label'] == '存在碳指标下降线索，转型潜力待验证'
    action = result['actions'][0]
    assert action['id'] == 'carbon_divergence' and action['priority'] == 'P0'
    assert len(action['evidence_ids']) == 4
    assert all(a['kind'] == 'hypothesis' for a in result['actions'])


@pytest.mark.parametrize('field,value', [
    ('is_current', False), ('review_state', 'unreviewed'), ('status', 'unknown'),
    ('status', 'conflict'), ('status', 'missing_marker'), ('value', None),
    ('value', '-1'), ('evidence_ids', []), ('evidence_ids', ['foreign']),
    ('boundary_key', None), ('method_text', ''), ('canonical_unit', 'kg'),
    ('metric_year', 2022), ('revision', 8), ('report_id', 'foreign'),
])
def test_unusable_or_changed_record_cannot_support_trend(field, value):
    data = inputs()
    data['records'][1][field] = value
    result = build_financial_insights(**data)
    assert not result['trends']
    assert result['performance']['label'] == '整体环境表现待判断'
    assert result['actions'][0]['id'] == 'comparability'


@pytest.mark.parametrize('field,value', [
    ('is_current', False), ('status', 'needs_review'), ('status', 'undefined'),
    ('percent_change', '-99'), ('delta', '-99'), ('unit', 'kg'),
    ('older_record_id', 'foreign'), ('evidence_ids', []), ('revision', 8),
])
def test_unusable_or_inconsistent_comparison_cannot_support_trend(field, value):
    data = inputs()
    data['comparisons'][0][field] = value
    assert not build_financial_insights(**data)['trends']


@pytest.mark.parametrize('decision', ['insufficient_evidence', 'reopen'])
def test_unresolved_human_limitations_override_confirmed_records(decision):
    data = inputs()
    data['review_dispositions'] = [dict(target_type='metric', target_id=data['records'][0]['record_id'], decision=decision)]
    assert not build_financial_insights(**data)['trends']


def test_missing_evidence_and_wrong_evidence_year_block_trend():
    data = inputs()
    data['evidence'].pop()
    assert not build_financial_insights(**data)['trends']
    data = inputs()
    data['evidence'][0]['column_year'] = 2024
    assert not build_financial_insights(**data)['trends']


def test_scope3_category_changes_and_missing_intensity_denominator_block_trends():
    data = inputs('E03')
    data['records'][1]['scope3_categories'] = ['售出产品使用']
    assert not build_financial_insights(**data)['trends']
    for r in data['records']:
        r['scope3_categories'] = []
    assert not build_financial_insights(**data)['trends']
    data = inputs('E02')
    for r in data['records']:
        r['denominator'] = None
    assert not build_financial_insights(**data)['trends']


def test_oversized_legacy_values_do_not_break_page_or_export_analysis():
    data = inputs()
    data['records'][0]['value'] = '1' * 80
    assert not build_financial_insights(**data)['trends']


def test_selected_period_does_not_reuse_old_comparisons():
    data = inputs(years=(2021, 2022))
    data['selected_years'] = [2023, 2024]
    assert not build_financial_insights(**data)['trends']


def test_zero_rounded_percentage_retains_exact_direction_and_multiyear_period():
    result = build_financial_insights(**inputs(old='1000000', new='999999', years=(2021, 2024)))
    trend = result['trends'][0]
    assert trend['direction'] == 'decrease' and trend['period'] == [2021, 2024]
    assert trend['percent_change'] == '-0.00'


def test_duplicate_comparison_is_idempotent_but_parallel_series_need_selection():
    data = inputs()
    data['comparisons'].append(deepcopy(data['comparisons'][0]))
    assert len(build_financial_insights(**data)['trends']) == 1
    other = inputs(old='200', new='160')
    for r in other['records']:
        r['record_id'] += '_parallel'
    other['comparisons'] = [compare_records(*other['records'])]
    data['records'] += other['records']
    data['comparisons'] += other['comparisons']
    assert not build_financial_insights(**data)['trends']


def target_checks():
    return [dict(check_id=f'T0{i}', status='met', review_state='confirmed',
                 is_current=True, revision=7, target_key='same', evidence_ids=['target']) for i in range(1, 5)]


def test_target_tracking_requires_one_reviewed_target_and_never_proves_financial_capacity():
    data = inputs()
    data.update(records=[], comparisons=[], checks=target_checks(), evidence=[dict(evidence_id='target')])
    result = build_financial_insights(**data)
    assert result['transition_potential']['target_tracking_confirmed']
    assert '不代表进度达标或资金充足' in result['transition_potential']['explanation']
    for field, value in [('target_key', None), ('target_key', 'other'), ('review_state', 'unreviewed'),
                         ('is_current', False), ('evidence_ids', ['foreign'])]:
        changed = deepcopy(data)
        changed['checks'][0][field] = value
        assert not build_financial_insights(**changed)['transition_potential']['target_tracking_confirmed']
    data['review_dispositions'] = [dict(target_type='check', target_id='T01', decision='reopen')]
    assert not build_financial_insights(**data)['transition_potential']['target_tracking_confirmed']


@pytest.mark.parametrize('metric,action', [('E03', 'value_chain'), ('E04', 'energy_cost'),
                                         ('E05', 'water_exposure'), ('E06', 'water_exposure')])
def test_resource_and_supply_chain_advice_is_specific_and_conditional(metric, action):
    result = build_financial_insights(**inputs(metric))
    assert action in {a['id'] for a in result['actions']}
    if metric != 'E03':
        assert result['transition_potential']['label'] == '转型潜力待验证'
    assert all(a['next_step'] and a['required_materials'] for a in result['actions'])


@pytest.mark.parametrize('new,phrase', [('80', '才可能支持竞争优势'), ('120', '可能形成竞争压力'), ('100', '不能单独证明效率停滞')])
def test_intensity_advice_reflects_direction(new, phrase):
    result = build_financial_insights(**inputs('E02', new=new))
    advice = next(a for a in result['actions'] if a['id'] == 'intensity_driver')
    assert phrase in advice['conditional_impact']


def test_exports_include_same_revision_research_and_restrictions(tmp_path):
    data = inputs()
    store = ArtifactStore(tmp_path)
    bundle = build_export_bundle('t1', 7, 7, data['records'], {}, [], data['comparisons'],
                                 data['evidence'], 'disclosure-v0.1', [], store)
    contents = {a['format']: store.get_content(a['artifact_id']).decode() for a in bundle['artifacts']}
    payload = json.loads(contents['json'])
    assert payload['financial_insights'] == build_financial_insights(**data)
    assert '企业判断与金融研究建议' in contents['markdown']
    assert 'ev_E01_2023' in contents['markdown']
    assert '待结构化核对' in contents['markdown']


def test_input_state_is_not_mutated_and_empty_data_does_not_imply_poor_performance():
    data = inputs()
    before = deepcopy(data)
    build_financial_insights(**data)
    assert data == before
    result = build_financial_insights([], [], [], [], 0)
    assert not result['trends']
    assert result['transition_potential']['label'] == '转型潜力待验证'
    assert {m['id'] for m in result['material_requests']} == {'annual_reports', 'transition_projects', 'peer_benchmark'}


def test_page_export_and_human_limitation_use_same_conclusions():
    from test_web import build_client
    from esg_app.parse_repository import read_business, save_business
    from esg_app.retrieval import Evidence, EvidenceStore

    client = build_client()
    data = inputs()
    for r in data['records']:
        r.update(report_id='rpt_1', task_id='task_web')
    for e in data['evidence']:
        e['report_id'] = 'rpt_1'
    client.app.state.evidence = EvidenceStore([
        Evidence(e['evidence_id'], e['report_id'], 1, None, 'table', '已核对环境指标', column_year=e['column_year'])
        for e in data['evidence']
    ])
    with client.app.state.tasks.transaction() as db:
        state = read_business(db, 'task_web')
        state.update(records=data['records'], comparisons=data['comparisons'], checks=[])
        save_business(db, 'task_web', state)
    html = client.get('/?task_id=task_web').text
    assert '范围1+2温室气体排放总量下降' in html
    assert '核对排放变化对应的碳成本敞口' in html
    assert 'ev_E01_2023 · PDF p1' in html

    def export(revision):
        response = client.post('/tasks/task_web/exports', json={'expected_revision': revision})
        assert response.status_code == 200, response.text
        artifact = next(a for a in response.json()['data']['artifacts'] if a['format'] == 'json')
        return client.get(artifact['download_url']).json()['financial_insights']

    assert export(7) == build_financial_insights(**data)
    response = client.post('/tasks/task_web/review-dispositions', json=dict(
        expected_revision=7, target_type='metric', target_id=data['records'][0]['record_id'],
        decision='insufficient_evidence', reason='补核后发现边界尚待确认',
        search_scope='登记报告全部相关表格和脚注', missing_material='范围变化说明',
        limitations='不得继续作确定趋势判断',
    ))
    assert response.status_code == 200, response.text
    html = client.get('/?task_id=task_web').text
    assert '整体环境表现待判断' in html
    assert '范围1+2温室气体排放总量下降' not in html
    assert '已过期' in html
    updated = export(8)
    assert updated['revision'] == 8 and not updated['trends']
