"""Presentation-only formatting; never derive scores or metric values here."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
import json
from jinja2 import Undefined
from pathlib import Path
from urllib.parse import quote

STATUS_LABELS = {
    "extracted": "已提取",
    "unknown": "未知",
    "missing_marker": "原文明示缺失",
    "conflict": "数据冲突",
    "parse_error": "解析问题",
    "unreviewed": "待复核",
    "confirmed": "已人工确认",
    "rejected": "已拒绝",
    "met": "满足",
    "partial": "部分满足",
    "not_met": "不满足",
    "not_applicable": "不适用",
    "queued": "排队中",
    "running": "运行中",
    "waiting_review": "待人工复核",
    "waiting_budget": "费用检查点暂停，待核对授权",
    "completed": "本轮运行结束",
    "completed_with_limitations": "核查流程已完成，存在使用限制",
    "failed": "运行失败",
    "cancelled": "已取消",
    "needs_review": "可比性待复核",
    "not_comparable": "不可比",
    "comparable": "可比",
    "undefined": "无法计算",
    "insufficient_evidence": "证据不足，最终分未定",
    "no_applicable_items": "无适用项",
    "reference_score": "参考分",
    "final_score": "最终分",
}

# Short user-facing labels; detailed scoring conditions remain in the rulebook.
CHECK_NAMES = {
    'C01': '运营碳排放总量与强度', 'C02': '价值链排放的覆盖范围',
    'C03': '能源消耗总量与构成', 'C04': '用水与废弃物数据',
    'Q01': '数值与单位是否清楚', 'Q02': '数据所属年度是否明确',
    'Q03': '碳排放强度的计算分母', 'Q04': '缺失、零值与估算的说明',
    'B01': '统计范围与排除项', 'B02': '核算方法与标准',
    'B03': '排放因子与单位换算依据', 'B04': '估算及不确定性说明',
    'Y01': '历史年度数据是否齐全', 'Y02': '跨年单位与定义是否一致',
    'Y03': '统计范围和方法的变化', 'Y04': '历史数据调整与可比性',
    'T01': '碳目标的基准年与基准值', 'T02': '碳目标的期限与降幅',
    'T03': '碳目标的类型与覆盖范围', 'T04': '碳目标的本期进展与依据',
}


def present(value):
    return (
        "待补齐"
        if isinstance(value, Undefined)
        else "未提供" if value is None else "空字符串" if value == "" else str(value)
    )


def percent(value):
    if value is None or value == "":
        return "未定"
    try:
        number = Decimal(str(value))
        return f"{number * 100:.2f}%" if number.is_finite() else "未定"
    except InvalidOperation:
        return "未定"


def evidence_view(evidence):
    """Ignore supplied viewer_url; construct same-origin links from bound evidence."""
    value = evidence.to_dict()
    rid, page = value.get("report_id", ""), value.get("pdf_page")
    value["viewer_url"] = None
    if (
        isinstance(rid, str)
        and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", rid)
        and type(page) is int
        and page > 0
    ):
        value["viewer_url"] = f'/api/reports/{quote(rid, safe="")}/pdf#page={page}'
    return value


METRIC_NAMES = {
    key: value["name"]
    for key, value in json.loads(
        (Path(__file__).parent / "rules/metric-dictionary.json").read_text(
            encoding="utf-8"
        )
    )["metrics"].items()
}


def points(value):
    if value is None:
        return "未定"
    try:
        number = Decimal(str(value))
        return (
            str(number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            if number.is_finite()
            else "未定"
        )
    except InvalidOperation:
        return "未定"
