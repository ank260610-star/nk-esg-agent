"""Green-claim screening preserves attribution, scope, uncertainty and provenance."""
from copy import deepcopy
import json

import pytest

from esg_app.financial_insights import build_financial_insights
from esg_app.greenwashing import screen_green_claims
from esg_app.exports import ArtifactStore, build_export_bundle
from test_financial_insights import inputs

CLAIM = '本集团2024年较2023年范围1+2排放总量下降20%。'


def data_for(text=CLAIM, metric='E01', new='120', report_id='byd_r1'):
    data = inputs(metric=metric, new=new)
    data['evidence'].append(dict(evidence_id='claim_source', report_id=report_id,
                                 pdf_page=6, kind='text', text=text, column_year=None))
    return data


def screen(data):
    financial = build_financial_insights(**data)
    return screen_green_claims(data['evidence'], financial, data['records'])


def test_supported_counter_evidence_is_a_review_lead_not_an_accusation():
    result = screen(data_for())
    claim = result['findings'][0]
    assert claim['status'] == 'potential_inconsistency'
    assert claim['review_state'] == 'needs_review'
    assert claim['quote'] == CLAIM and claim['pdf_page'] == 6
    assert claim['evidence_ids'] == ['claim_source', 'ev_E01_2023', 'ev_E01_2024']
    assert claim['supporting_comparison_ids'] and len(claim['supporting_record_ids']) == 2
    assert claim['alternative_explanation'] and claim['next_step'] and claim['required_materials']
    assert '不作漂绿' in result['limitations'][0]
    assert result['revision'] == 7


@pytest.mark.parametrize('scope', ['范围1+2', '范围一及范围二', '范围1和2', 'Scope 1 + 2'])
def test_combined_scope_aliases(scope):
    assert screen(data_for(CLAIM.replace('范围1+2', scope)))['findings'][0]['status'] == 'potential_inconsistency'


@pytest.mark.parametrize('text', [
    '本集团2024年较2023年碳排放总量下降20%。',
    '本集团范围1+2排放总量下降20%。',
    '本集团2024年范围1+2排放总量下降20%。',
    '本集团2023年较2022年范围1+2排放总量下降20%。',
    '本集团2024年较2023年某工厂范围1+2排放总量下降20%。',
    '本集团2024年较2023年中国区范围1+2排放总量下降20%。',
    '本集团2024年较2023年各项排放均下降。',
])
def test_ambiguous_period_scope_and_local_operations_do_not_form_counter_evidence(text):
    findings = screen(data_for(text))['findings']
    assert findings and all(c['status'] != 'potential_inconsistency' for c in findings)
    assert all(not c['supporting_comparison_ids'] for c in findings)


def test_explicit_yoy_year_matches_only_consecutive_comparison():
    assert screen(data_for('本集团2024年范围1+2排放总量同比下降20%。'))['findings'][0]['status'] == 'potential_inconsistency'
    data = inputs(years=(2021, 2024), new='120')
    data['evidence'] += data_for('本集团2024年范围1+2排放总量同比下降20%。')['evidence'][-1:]
    assert screen(data)['findings'][0]['status'] != 'potential_inconsistency'


@pytest.mark.parametrize('text,status', [
    ('本集团计划2030年实现碳中和。', 'target_review'),
    ('本集团未来将实现全面减排。', 'target_review'),
    ('本集团以2023年为基准，目标2024年范围1+2排放总量下降20%。', 'target_review'),
    ('例如本集团2024年较2023年范围1+2排放总量下降20%。', 'context_review'),
    ('媒体报道本集团2024年较2023年范围1+2排放总量下降20%。', 'context_review'),
    ('供应商表示本集团2024年较2023年范围1+2排放总量下降20%。', 'context_review'),
    ('本集团2024年较2023年范围1+2排放总量下降，并不代表整体改善。', 'context_review'),
    ('2024年较2023年范围1+2排放总量下降20%。', 'context_review'),
    ('本集团已实现碳中和。', 'scope_review'),
    ('本集团已实现零碳运营。', 'scope_review'),
    ('本集团全面绿色。', 'scope_review'),
    ('本集团实现显著减排。', 'scope_review'),
    ('本集团2024年较2023年因出售业务，范围1+2排放总量下降20%。', 'boundary_review'),
])
def test_context_target_zero_carbon_and_boundary_are_separate_review_categories(text, status):
    result = screen(data_for(text))
    assert result['findings']
    assert all(c['status'] == status for c in result['findings'])
    assert not result['status_counts']['potential_inconsistency']


def test_intensity_improvement_is_not_interpreted_as_total_reduction():
    data = data_for('本集团2024年较2023年范围1+2排放强度下降20%。')
    intensity = inputs('E02', new='80')
    for key in ('records', 'comparisons', 'evidence'):
        data[key] += intensity[key]
    claim = screen(data)['findings'][0]
    assert claim['claim_type'] == 'intensity_reduction'
    assert claim['status'] == 'direction_consistent'
    assert all('E02' in rid for rid in claim['supporting_record_ids'])
    assert '尚未核实声明幅度' in claim['reason']
    result = screen(data_for('本集团2024年较2023年单位产值碳排放下降20%。'))
    assert not result['status_counts']['potential_inconsistency']


def test_all_scope_statement_can_be_countered_by_a_verified_scope3_increase():
    data = data_for('本集团2024年较2023年各范围温室气体排放均下降。', new='80')
    scope3 = inputs('E03', new='120')
    for key in ('records', 'comparisons', 'evidence'):
        data[key] += scope3[key]
    claim = screen(data)['findings'][0]
    assert claim['status'] == 'potential_inconsistency'
    assert all('E03' in rid for rid in claim['supporting_record_ids'])


def test_intensity_increase_does_not_counter_an_all_scope_absolute_reduction_statement():
    data = data_for('本集团2024年较2023年各范围温室气体排放均下降。', new='80')
    intensity = inputs('E02', new='120')
    for key in ('records', 'comparisons', 'evidence'):
        data[key] += intensity[key]
    assert not screen(data)['status_counts']['potential_inconsistency']


@pytest.mark.parametrize('scope', ['范围1+2+3', '范围1+2及范围3', 'Scope 1+2+3'])
def test_combined_scope123_cannot_be_countered_by_scope12_only(scope):
    assert not screen(data_for(CLAIM.replace('范围1+2', scope)))['status_counts']['potential_inconsistency']


@pytest.mark.parametrize('change', ['stale', 'unreviewed', 'restricted', 'different_report', 'different_period'])
def test_invalid_comparisons_never_support_a_risk_claim(change):
    data = data_for()
    if change == 'stale':
        data['comparisons'][0]['is_current'] = False
    elif change == 'unreviewed':
        data['records'][0]['review_state'] = 'unreviewed'
    elif change == 'restricted':
        data['review_dispositions'] = [dict(target_type='metric', target_id=data['records'][0]['record_id'], decision='insufficient_evidence')]
    elif change == 'different_report':
        data['evidence'][-1]['report_id'] = 'other_report'
    else:
        data['selected_years'] = [2022, 2023]
    claim = screen(data)['findings'][0]
    assert claim['status'] == 'evidence_insufficient'
    assert not claim['supporting_comparison_ids']


def test_quote_offsets_preserve_linebreaks_stable_identity_and_input_state():
    data = data_for('  \n本集团2024年较2023年范围1 + 2排放总量\n下降20%。\n普通说明。')
    before = deepcopy(data)
    claim = screen(data)['findings'][0]
    original = data['evidence'][-1]['text']
    assert original[claim['quote_start']:claim['quote_end']] == claim['quote']
    assert '\n下降' in claim['quote']
    assert screen(data)['findings'][0]['claim_id'] == claim['claim_id']
    assert data == before


def test_long_context_is_not_used_as_a_precise_assertion():
    data = data_for('本集团' + '说明' * 350 + '2024年较2023年范围1+2排放总量下降20%。')
    claim = screen(data)['findings'][0]
    assert claim['context_truncated'] and len(claim['quote']) <= 600
    assert '排放总量下降' in claim['quote']
    assert data['evidence'][-1]['text'][claim['quote_start']:claim['quote_end']] == claim['quote']
    assert claim['status'] == 'context_review'


def test_coverage_limits_and_duplicates_are_visible(monkeypatch):
    data = data_for()
    data['evidence'].append(deepcopy(data['evidence'][-1]))
    assert screen(data)['coverage']['candidate_count'] == 1
    for i in range(45):
        data['evidence'].append(dict(evidence_id=f'c_{i}', report_id='byd_r1', pdf_page=10+i,
                                     kind='text', text='本集团已实现碳中和。'))
    result = screen(data)
    assert len(result['findings']) == 40 and result['coverage']['display_truncated']
    assert result['findings'][0]['status'] == 'potential_inconsistency'
    monkeypatch.setattr('esg_app.greenwashing.MAX_CANDIDATES', 3)
    result = screen(data)
    assert result['coverage']['candidate_limit_reached']
    assert result['coverage']['scanned_sources'] < result['coverage']['text_sources']


def test_no_text_and_no_match_are_not_clean_bills_of_health():
    assert '尚无可扫描' in screen(inputs())['summary']
    result = screen(data_for('本集团披露环境数据。'))
    assert not result['findings']
    assert '未检出不代表没有风险' in ''.join(result['limitations'])
    data = data_for()
    data['evidence'][-1]['kind'] = 'table'
    assert not screen(data)['findings']


def test_report_text_is_inert_and_export_is_same_revision(tmp_path):
    text = '本集团已实现碳中和 <img src=x onerror=alert(1)> ![x](https://evil.invalid/x)。'
    data = data_for(text)
    store = ArtifactStore(tmp_path)
    bundle = build_export_bundle('t1', 7, 7, data['records'], {}, [], data['comparisons'],
                                 data['evidence'], 'disclosure-v0.1', [], store)
    contents = {a['format']: store.get_content(a['artifact_id']).decode() for a in bundle['artifacts']}
    parsed = json.loads(contents['json'])
    assert parsed['green_claims'] == screen(data)
    assert '<img' not in contents['markdown'] and '&lt;img' in contents['markdown']
    assert '![x](' not in contents['markdown']
    assert 'PDF第6页' in contents['markdown'] and '漂绿风险线索核查' in contents['markdown']


def test_page_export_evidence_limits_and_review_invalidation():
    from test_web import build_client
    from esg_app.parse_repository import read_business, save_business
    from esg_app.retrieval import Evidence, EvidenceStore

    client = build_client()
    data = data_for(CLAIM + '<img src=x onerror=alert(1)>')
    for r in data['records']:
        r.update(report_id='rpt_1', task_id='task_web')
    for e in data['evidence']:
        e['report_id'] = 'rpt_1'
    # The claim source occurs after the initial 20-source display budget.
    contexts = [Evidence(f'context_{i}', 'rpt_1', i+1, None, 'text', '普通正文') for i in range(25)]
    client.app.state.evidence = EvidenceStore(contexts + [
        Evidence(e['evidence_id'], e['report_id'], e.get('pdf_page', 1), None,
                 e.get('kind', 'table'), e.get('text', '指标原文'), column_year=e.get('column_year'))
        for e in data['evidence']
    ] + [Evidence('foreign', 'foreign_report', 1, None, 'text', '其他任务的秘密：本集团全面绿色。')])
    with client.app.state.tasks.transaction() as db:
        state = read_business(db, 'task_web')
        state.update(records=data['records'], comparisons=data['comparisons'], checks=[])
        save_business(db, 'task_web', state)
    client.app.state.checks['task_web'] = []
    page = client.get('/?task_id=task_web').text
    assert '潜在不一致，待核查' in page
    assert 'claim_source · PDF p6' in page and 'id="ev-claim_source"' in page
    assert '<img src=x' not in page and '&lt;img src=x' in page
    assert '其他任务的秘密' not in page

    def export(revision):
        response = client.post('/tasks/task_web/exports', json={'expected_revision': revision})
        assert response.status_code == 200, response.text
        artifact = next(a for a in response.json()['data']['artifacts'] if a['format'] == 'json')
        return client.get(artifact['download_url']).json()['green_claims']

    assert export(7) == screen(data | {'evidence': [e.to_dict() for e in client.app.state.evidence.items if e.report_id == 'rpt_1']})
    response = client.post('/tasks/task_web/review-dispositions', json=dict(
        expected_revision=7, target_type='metric', target_id=data['records'][0]['record_id'],
        decision='insufficient_evidence', reason='组织边界尚待补核', search_scope='声明与表格原文',
        missing_material='边界解释', limitations='不得继续形成确定趋势',
    ))
    assert response.status_code == 200, response.text
    page = client.get('/?task_id=task_web').text
    assert '潜在不一致，待核查' not in page
    assert '支持证据待核对' in page and '已过期' in page
    updated = export(8)
    assert updated['revision'] == 8 and not updated['status_counts']['potential_inconsistency']
