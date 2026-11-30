"""Evidence-bound research conclusions; disclosure scores never imply greenness."""
from __future__ import annotations

from decimal import DecimalException

from .comparison import compare_records, parse_decimal
from .rules_registry import METRIC_TO_CHECKS

INSIGHT_VERSION = "financial-insights-v0.1"
METRIC_NAMES = {
    "E01": "范围1+2温室气体排放总量", "E02": "范围1+2排放强度",
    "E03": "已披露范围3排放量", "E04": "能源总耗量",
    "E05": "总取水量", "E06": "总耗水量",
}
MATERIAL_REQUESTS = [
    {"id": "annual_reports", "title": "同期年度报告及财务字段",
     "purpose": "核对营收、能源支出、经营现金流、资本开支、现金和有息债务，判断转型资金承受能力。",
     "status": "待结构化核对"},
    {"id": "transition_projects", "title": "转型项目与资金安排",
     "purpose": "补充项目投资额、资金来源、实施进度、预计节能减排量及收益测算依据，检验目标实施能力。",
     "status": "待结构化核对"},
    {"id": "peer_benchmark", "title": "同年度、同业务口径的同行样本",
     "purpose": "对齐业务范围、单位和强度分母后再比较；没有基准时不判断行业领先。",
     "status": "待建立可比基准"},
]


def _current(item, revision):
    version = item.get("revision", 0)
    return item.get("is_current", True) is True and type(version) is int and version <= revision


def _supported(item, evidence_by_id, report_id=None, year=None):
    ids = item.get("evidence_ids") or []
    return bool(ids) and all(
        eid in evidence_by_id
        and (report_id is None or evidence_by_id[eid].get("report_id") == report_id)
        and (year is None or evidence_by_id[eid].get("column_year") in (None, year))
        for eid in ids
    )


def _trends(records, comparisons, evidence_by_id, revision, blocked, selected_years):
    """Use stored comparisons only; recheck their inputs rather than trusting a label."""
    by_id = {r["record_id"]: r for r in records if r.get("record_id")}
    years = sorted(set(selected_years or [r.get("metric_year") for r in records
                                         if type(r.get("metric_year")) is int]))
    period = tuple(years[-2:]) if len(years) >= 2 else ()
    candidates = {}
    for comparison in comparisons:
        if not _current(comparison, revision) or comparison.get("status") != "comparable":
            continue
        older = by_id.get(comparison.get("older_record_id"))
        newer = by_id.get(comparison.get("newer_record_id"))
        if older is None or newer is None:
            continue
        metric = older.get("metric_id")
        if metric not in METRIC_NAMES or (older.get("metric_year"), newer.get("metric_year")) != period:
            continue
        if any(not _current(r, revision) or r.get("record_id") in blocked
               or not r.get("report_id")
               or r.get("status") != "extracted" or r.get("review_state") != "confirmed"
               or not _supported(r, evidence_by_id, r.get("report_id"), r.get("metric_year"))
               or parse_decimal(r.get("value")) is None or parse_decimal(r["value"]) < 0
               for r in (older, newer)):
            continue
        if not comparison.get('comparison_id') or not _supported(comparison, evidence_by_id):
            continue
        if metric == 'E02' and any(not isinstance(r.get('denominator'), dict)
                                  or not r['denominator'].get('kind') or not r['denominator'].get('unit')
                                  for r in (older, newer)):
            continue
        if metric == 'E03' and (not older.get('scope3_categories')
                                or set(older['scope3_categories']) != set(newer.get('scope3_categories') or [])):
            continue
        try:
            expected = compare_records(older, newer, same_company=True)
        except DecimalException:
            continue
        if (expected["status"] != "comparable"
                or comparison.get("unit") != expected["unit"]
                or any(parse_decimal(comparison.get(k)) != parse_decimal(expected[k])
                       for k in ("delta", "percent_change"))
                or not set(expected["evidence_ids"]) <= set(comparison["evidence_ids"])):
            continue
        key = (older["record_id"], newer["record_id"])
        candidates.setdefault(metric, {})[key] = (comparison, older, newer)
    trends = []
    for metric in METRIC_NAMES:
        # Multiple current series for one metric/period need explicit selection.
        options = candidates.get(metric, {})
        if len(options) != 1:
            continue
        comparison, older, newer = next(iter(options.values()))
        delta = parse_decimal(comparison["delta"])
        direction = "decrease" if delta < 0 else "increase" if delta > 0 else "stable"
        word = {"decrease": "下降", "increase": "上升", "stable": "持平"}[direction]
        caveat = {
            "E01": "仅描述已核对范围1+2的区间变化，不代表完整价值链减排。",
            "E02": "强度变化不等于绝对减排；营收分母还受价格和业务结构影响，不能直接归因于技术进步。",
            "E03": "仅适用于原记录已核对的范围3类别，不默认覆盖完整价值链。",
            "E04": "总耗量变化不直接证明能效或能源费用变化，需结合产出、能源结构和采购价格。",
            "E05": "取水量变化不直接证明水效率或水风险变化，需结合产出、场所和当地水资源条件。",
            "E06": "耗水量变化不直接证明水效率或水风险变化，需结合产出、场所和当地水资源条件。",
        }[metric]
        trends.append({
            "metric_id": metric, "kind": "calculation", "direction": direction,
            "title": f"{METRIC_NAMES[metric]}{word}",
            "period": list(period), "percent_change": comparison["percent_change"],
            "delta": comparison["delta"], "unit": comparison["unit"],
            "explanation": caveat,
            "record_ids": [older["record_id"], newer["record_id"]],
            "comparison_id": comparison["comparison_id"],
            "evidence_ids": sorted(set(older["evidence_ids"] + newer["evidence_ids"])),
        })
    return trends


def build_financial_insights(records, comparisons, checks, evidence, revision,
                             review_dispositions=None, selected_years=None):
    evidence_by_id = {e["evidence_id"]: e for e in evidence if e.get("evidence_id")}
    restricted = [d for d in review_dispositions or []
                  if d.get("decision") in ("insufficient_evidence", "reopen") or d.get("needs_recheck")]
    blocked_records = {d["target_id"] for d in restricted if d.get("target_type") == "metric"}
    blocked_checks = {d["target_id"] for d in restricted if d.get("target_type") == "check"}
    for record in records:
        if record.get('record_id') in blocked_records:
            blocked_checks.update(METRIC_TO_CHECKS.get(record.get('metric_id'), ()))
    trends = _trends(records, comparisons, evidence_by_id, revision, blocked_records, selected_years)
    by_metric = {t["metric_id"]: t for t in trends}
    carbon = [t for t in trends if t["metric_id"] in ("E01", "E02", "E03")]
    declines = [t for t in carbon if t["direction"] == "decrease"]
    increases = [t for t in carbon if t["direction"] == "increase"]
    if declines and increases:
        performance = "已核对碳指标表现分化"
    elif declines:
        performance = "部分已核对碳指标下降"
    elif increases:
        performance = "部分已核对碳指标上升"
    else:
        performance = "整体环境表现待判断"

    targets = [c for c in checks if c.get("check_id") in ("T01", "T02", "T03", "T04")
               and _current(c, revision) and c["check_id"] not in blocked_checks
               and c.get("status") == "met" and c.get("review_state") == "confirmed"
               and c.get("target_key") and _supported(c, evidence_by_id)]
    target_ready = (len(targets) == 4 and len({c["check_id"] for c in targets}) == 4
                    and len({c["target_key"] for c in targets}) == 1)
    potential = ("存在碳指标下降线索，转型潜力待验证" if declines
                 else "已有目标追踪依据，实施能力待验证" if target_ready else "转型潜力待验证")
    target_note = ("同一核心碳目标的基准、期限、范围和进展已有人工确认的披露依据；不代表进度达标或资金充足。"
                   if target_ready else "核心碳目标尚缺同一目标下、已确认且可追溯的完整追踪依据。")
    actions = []

    def action(identifier, title, basis, impact, next_step, materials, priority="P1"):
        actions.append({"id": identifier, "kind": "hypothesis", "priority": priority,
                        "title": title, "basis": basis,
                        "conditional_impact": impact, "next_step": next_step,
                        "required_materials": materials,
                        "evidence_ids": sorted({eid for t in basis for eid in t["evidence_ids"]})})

    absolute, intensity = by_metric.get("E01"), by_metric.get("E02")
    if absolute and intensity and absolute["direction"] == "increase" and intensity["direction"] == "decrease":
        action("carbon_divergence", "优先核对总量增长与强度下降的原因", [absolute, intensity],
               "若总量增长涉及需履约的排放且缺少足够配额或其他覆盖安排，碳成本敞口可能扩大；强度下降本身不能排除这一风险。",
               "分别核对产量、价格、业务结构和排放边界，追踪绝对排放路径，再确认履约覆盖范围。",
               ["分业务产出与营收", "适用履约设施及配额", "绝对排放目标与实施项目"], "P0")
    elif absolute:
        action("carbon_cost", "核对排放变化对应的碳成本敞口", [absolute],
               "若相关排放适用碳定价或履约机制，变化可能影响履约成本；实际影响取决于覆盖范围、配额、价格和成本转嫁能力。",
               "按适用设施核对履约缺口及价格假设，不将企业总排放直接乘以碳价。",
               ["履约覆盖与配额", "实际交易或采购价格", "成本转嫁安排"])
    if intensity:
        intensity_impact = {
            'decrease': '只有强度改善来自可持续运营变化，且客户有相关采购要求时，才可能支持竞争优势；尚不能认定收入或利润已增长。',
            'increase': '若强度上升对应单位产品碳负担增加，且客户有相关采购要求，可能形成竞争压力；需先排除价格或营收分母变化，尚不能认定订单或利润已受损。',
            'stable': '强度持平不能单独证明效率停滞或竞争力稳定；财务影响仍取决于产品结构、成本和客户采购要求。',
        }[intensity['direction']]
        action("intensity_driver", "检验强度变化与低碳竞争力的联系", [intensity],
               intensity_impact,
               "拆分价格、营收和产品结构影响，并核对单位产品排放、客户要求及订单证据。",
               ["强度分母构成", "单位产品排放", "客户采购要求及订单"])
    if by_metric.get("E04"):
        action("energy_cost", "开展能源费用与节能项目尽调", [by_metric["E04"]],
               "在能源结构、价格及合同条件可比时，耗量变化可能影响能源支出；当前未核对费用，不量化利润影响。",
               "补齐分能源耗量与采购价格，区分产出变化和节能效果；有项目投资及净节省数据后再测算回收期。",
               ["分能源采购量和价格", "产量或业务量", "项目投资额及年度净节省"])
    water = [by_metric[m] for m in ("E05", "E06") if m in by_metric]
    if water:
        action("water_exposure", "核对重点场所的供水与生产连续性", water,
               "若重要生产场所位于水资源紧张地区且缺少替代水源，可能出现采购成本或生产连续性风险；用水总量不能单独证明风险等级。",
               "按场所核对取耗水、当地水资源条件、水价及替代供水安排。",
               ["重点场所位置与取耗水量", "当地供水条件和水价", "备用水源及应急计划"])
    if by_metric.get("E03"):
        action("value_chain", "核对价值链排放与供应链要求", [by_metric["E03"]],
               "若客户或采购合同设有碳数据要求，范围3数据和减排能力可能影响供应商准入或订单；尚无证据证明订单已受影响。",
               "核对已覆盖类别、重要缺口及供应商和客户的实际合同要求。",
               ["范围3类别覆盖", "供应商碳数据", "客户与采购合同要求"])
    if not trends:
        action("comparability", "先完成指标确认和跨年可比性核查", [],
               "当前证据尚不能支撑企业环境趋势或相关财务影响的确定判断。",
               "核对至少两个年度的数值、单位、范围及方法，完成人工确认后重新生成跨年比较。",
               ["同企业至少两个年度的环境指标原文", "边界与方法说明"], "P0")
    action("transition_capacity", "核对转型投入与资金承受能力", declines,
           "若项目具备可核对的减排收益且资金安排可持续，才可能形成转型机会；目标披露完整不能证明融资优势或项目收益。",
           "将项目投资计划与经营现金流、到期债务及资金来源对照；绿色融资适配性还需核对具体项目、资金用途和适用标准。",
           ["同期年报", "项目预算及实施进度", "现金流、债务与资金来源"])
    return {
        "version": INSIGHT_VERSION, "revision": revision,
        "performance": {"label": performance,
                        "explanation": "仅描述选定年度、已确认且可比的指标变化；没有行业基准，暂不判断绿色程度或行业排名。"},
        "transition_potential": {"label": potential, "target_tracking_confirmed": target_ready,
                                 "explanation": target_note,
                                 "evidence_ids": sorted({eid for c in targets for eid in c["evidence_ids"]}) if target_ready else []},
        "trends": trends, "actions": actions,
        "material_requests": [dict(m) for m in MATERIAL_REQUESTS],
        "limitations": ["披露质量分不等于环境表现、转型潜力或投资价值。",
                        "财务字段、项目收益和同行基准尚未结构化核对；金融影响均为条件性研究线索。",
                        "资料不足不等于表现较差；不输出买卖建议、融资资格或合规认定。"],
    }
