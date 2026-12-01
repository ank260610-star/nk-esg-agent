"""复合单位别名归一：基于 E02 实机证据的单位分支回归。

单位字面值取自 E02-evidence-handoff-20261125 证据包中保留的
raw_unit / canonical_unit；数值与证据文本取自该包引用的原表证据，
仅作显式测试输入，不代表恢复出的原始模型候选。
"""

import pytest

from esg_app.model_extractor import grounded, unit_identity


RAW = "吨二氧化碳当量/万元营收"
CANONICAL = "tCO2e/万元营收"
EVIDENCE_TEXT = "温室气体排放密度（范围1+范围2） 2023 0.2049 吨二氧化碳当量/万元营收"


@pytest.mark.parametrize(
    "left,right",
    [
        # 证据包两年度实际保留的组合，及反向写法
        (RAW, CANONICAL),
        (CANONICAL, RAW),
        # 既有简单单位别名行为不得回退
        ("吨二氧化碳当量", "tCO2e"),
        ("兆瓦时", "MWh"),
        ("千瓦时", "kWh"),
        ("立方米", "m3"),
        # 分母规范化后相同仍应等价
        ("吨二氧化碳当量 / 万元营收", "tCO2e/万元营收"),
    ],
)
def test_equivalent_units_are_identified(left, right):
    assert unit_identity(left) == unit_identity(right)


@pytest.mark.parametrize(
    "left,right",
    [
        # 分母含义不同：万元营收 ≠ 亿元营收
        (RAW, "tCO2e/亿元营收"),
        (RAW, "tCO2e/万元产值"),
        ("吨二氧化碳当量/万元营收", "tCO2e/万元营收/年"),
        # 数量级不同不得靠别名替换抹平
        ("万吨二氧化碳当量/万元营收", CANONICAL),
        ("kgCO2e/万元营收", CANONICAL),
        # 分子不同
        ("MWh/万元营收", CANONICAL),
        # 缺分母不能等价于带分母
        (CANONICAL, "tCO2e"),
        (RAW, "吨二氧化碳当量"),
    ],
)
def test_non_equivalent_units_are_rejected(left, right):
    assert unit_identity(left) != unit_identity(right)


def test_grounded_accepts_cited_compound_unit_with_alias():
    """实机 E02 单位组合 + 引用文本应通过 grounded（显式测试输入）。"""
    candidate = {
        "raw_value": "0.2049",
        "value": "0.2049",
        "raw_unit": RAW,
        "canonical_unit": CANONICAL,
        "evidence_ids": ["ev1"],
    }
    assert grounded(candidate, {"ev1": {"text": EVIDENCE_TEXT}}) is True


def test_grounded_rejects_missing_unit_context():
    """单位字面串未出现在引用文本时仍须拒绝（缺证反例）。"""
    candidate = {
        "raw_value": "0.2049",
        "value": "0.2049",
        "raw_unit": RAW,
        "canonical_unit": CANONICAL,
        "evidence_ids": ["ev1"],
    }
    assert grounded(candidate, {"ev1": {"text": "温室气体排放密度 2023 0.2049"}}) is False


def test_grounded_rejects_wrong_denominator():
    candidate = {
        "raw_value": "0.2049",
        "value": "0.2049",
        "raw_unit": RAW,
        "canonical_unit": "tCO2e/亿元营收",
        "evidence_ids": ["ev1"],
    }
    assert grounded(candidate, {"ev1": {"text": EVIDENCE_TEXT}}) is False


def test_water_mass_unit_alias_is_grounded_without_conversion():
    # Synthetic evidence isolates the unit branch, not any live report/year.
    candidate = dict(raw_value='1,234.50',value='1234.50',raw_unit='吨',
                     canonical_unit='t',evidence_ids=['synthetic'])
    evidence = {'synthetic':{'text':'合成表格：2024 总耗水量 1,234.50 吨'}}
    assert unit_identity('吨') == unit_identity('t')
    assert grounded(candidate,evidence)
    candidate.update(raw_unit='t',canonical_unit='吨')
    assert grounded(candidate,{'synthetic':{'text':'合成表格：2024 总耗水量 1,234.50 t'}})


@pytest.mark.parametrize('canonical',['万吨','kg','m3','t/万元营收'])
def test_water_mass_alias_does_not_convert_scale_volume_or_denominator(canonical):
    candidate = dict(raw_value='1234.50',value='1234.50',raw_unit='吨',
                     canonical_unit=canonical,evidence_ids=['synthetic'])
    assert not grounded(candidate,{'synthetic':{'text':'合成表格：2024 总耗水量 1234.50 吨'}})


def test_water_mass_alias_still_requires_matching_value_and_unit_in_citation():
    candidate = dict(raw_value='1234.50',value='1234.50',raw_unit='吨',
                     canonical_unit='t',evidence_ids=['synthetic'])
    assert not grounded(candidate,{'synthetic':{'text':'合成表格：2024 总耗水量 1234.50'}})
    assert not grounded(candidate,{'synthetic':{'text':'合成表格：2024 总耗水量 9999.00 吨'}})


@pytest.mark.parametrize('unit', ['万吨', '千吨', '百吨', '亿吨', '万 吨', '毫吨', 'kt', 'mt', 'k t', '吨二氧化碳当量'])
def test_tonne_alias_rejects_different_or_prefixed_units_in_cited_text(unit):
    raw_unit = 't' if unit in ('kt', 'mt', 'k t') else '吨'
    candidate = dict(raw_value='1234.50', value='1234.50', raw_unit=raw_unit,
                     canonical_unit='t', evidence_ids=['synthetic'])
    assert not grounded(candidate, {'synthetic': {'text': f'合成表格：2024 总耗水量 1234.50 {unit}'}})


@pytest.mark.parametrize('unit,text', [
    ('吨', '合成表格：总耗水量1234.50吨'),
    ('吨', '合成表格：总耗水量（单位：吨）1234.50'),
    ('t', 'Total water consumption 1234.50 t'),
    ('t', 'Unit: t 2024: 1234.50'),
])
def test_tonne_alias_accepts_explicit_header_or_value_units(unit, text):
    candidate = dict(raw_value='1234.50', value='1234.50', raw_unit=unit,
                     canonical_unit='t', evidence_ids=['synthetic'])
    assert grounded(candidate, {'synthetic': {'text': text}})


@pytest.mark.parametrize('text', ['合成表格：1234.50 吨/万元营收', 'Total water 1234.50 total'])
def test_tonne_alias_rejects_ratio_unit_or_unit_letters_in_words(text):
    candidate = dict(raw_value='1234.50', value='1234.50', raw_unit='t' if 'total' in text else '吨',
                     canonical_unit='t', evidence_ids=['synthetic'])
    assert not grounded(candidate, {'synthetic': {'text': text}})


def test_reported_metric_tonne_co2e_is_equivalent_and_cited():
    # Reproduction from the supplied report table, with synthetic evidence identity.
    c = dict(metric_id='E01', raw_value='2,138,909.92', value='2138909.92',
             raw_unit='公吨二氧化碳当量', canonical_unit='tCO2e', evidence_ids=['e'])
    ev = {'e': {'text': '指标名称 单位 2024\n温室气体排放量（范围一+范围二） 公吨二氧化碳当量 2,138,909.92'}}
    assert unit_identity(c['raw_unit']) == unit_identity(c['canonical_unit'])
    assert grounded(c, ev)
    c.update(raw_unit='公吨二氧化碳当量/人', canonical_unit='tCO2e/人')
    assert grounded(c, {'e': {'text': '人均排放 公吨二氧化碳当量/人 2,138,909.92'}})
    c['canonical_unit'] = 'tCO2e/万元营收'
    assert not grounded(c, {'e': {'text': '人均排放 公吨二氧化碳当量/人 2,138,909.92'}})


@pytest.mark.parametrize('raw', ['万公吨二氧化碳当量', '千公吨二氧化碳当量', '英吨二氧化碳当量', '美吨二氧化碳当量'])
def test_metric_tonne_co2_alias_does_not_hide_scale_or_other_tonnes(raw):
    assert unit_identity(raw) != unit_identity('tCO2e')
    c = dict(raw_value='123', value='123', raw_unit='公吨二氧化碳当量', canonical_unit='tCO2e', evidence_ids=['e'])
    assert not grounded(c, {'e': {'text': '排放 123 '+raw}})
