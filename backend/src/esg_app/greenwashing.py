"""Conservative screening of report claims, never an adjudication of greenwashing."""
from __future__ import annotations

import hashlib
import re

VERSION = "green-claims-v0.1"
MAX_CARDS = 40
MAX_CANDIDATES = 500
_SENTENCE = re.compile(r"[^。！？!?；;]+[。！？!?；;]?")
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?:年度|年)")
_SCOPE12 = re.compile(r"(?:范围(?:1|一)(?:及|和|与|、|\+)(?:范围)?(?:2|二)|scope1(?:and|\+|&)(?:scope)?2)(?!\d)(?!(?:[+、及和与]|and)(?:范围|scope)?(?:3|三))")
_LIMITED = re.compile(r"工厂|园区|产品|车型|项目|场所|生产线|基地|办公|车间|门店|境内|在华|中国区|部分业务")
_FUTURE = re.compile(r"未来|计划|拟|力争|目标|承诺|将|预计|愿景|力求|争取|到20\d{2}年|20\d{2}年前")
_OTHER = re.compile(r"供应商|客户|同行|行业|例如|示例|假设|某公司|某企业|其他企业|案例|引述|引用|资料显示|研究显示|媒体|报道|第三方声称|被指|指控|他人")
_NEGATION = re.compile(r"未(?!来)|并非|没有|不能|不代表|不意味着|不等于|不构成|并不|尚不|并未|不应|不再")
_DIRECTION = r"(?:大幅|显著|持续|累计|同比|已|实现|有效|稳步|进一步|明显|约)*(?:下降|减少|降低)"
_RULES = (
    ("absolute_reduction", re.compile(r"(?:温室气体排放总量|碳排放总量|排放总量|总排放量|绝对排放量|绝对排放|温室气体排放量|碳排放量|碳排放|排放量)" + _DIRECTION)),
    ("intensity_reduction", re.compile(r"(?:碳排放强度|温室气体排放强度|排放强度|排放密度)" + _DIRECTION)),
    ("general_reduction", re.compile(r"显著减排|大幅减排|全面减排|实现(?:了)?减排")),
    ("all_scopes_reduction", re.compile(r"各(?:项|范围)?(?:碳|温室气体)?排放(?:均|全部|都)(?:实现)?(?:下降|减少|降低)")),
    ("net_zero", re.compile(r"碳中和|净零排放|零碳(?:运营|排放|工厂|园区)?")),
    ("broad_green", re.compile(r"全面绿色|完全绿色|全方位绿色|零环境影响|完全无污染|百分之百绿色|100[%％]绿色|非常绿色")),
)
_CLAIM_LABELS = {
    'absolute_reduction': '排放量下降声明', 'intensity_reduction': '排放强度下降声明',
    'general_reduction': '综合减排声明', 'all_scopes_reduction': '各范围排放下降声明',
    'net_zero': '零碳或碳中和声明', 'broad_green': '综合绿色声明',
}
_LABELS = {
    "potential_inconsistency": "潜在不一致，待核查",
    "evidence_insufficient": "支持证据待核对",
    "scope_review": "声明范围待核对",
    "boundary_review": "边界变化影响待核对",
    "target_review": "未来目标，实施依据待核对",
    "context_review": "声明主体或语境待核对",
    "direction_consistent": "已核对指标方向一致，仍需核查声明",
}


def _compact(text):
    return re.sub(r"\s+", "", text).lower().replace("＋", "+")


def _self_statement(text):
    return bool(re.search(r"本公司|本集团|本企业|我们", text)
                or re.match(r"(?:20\d{2}年(?:度)?[，,：:]?)?(?:公司|集团)", text))


def _period_matches(text, period):
    years = sorted({int(y) for y in _YEAR.findall(text)})
    if years == period:
        return True
    return (len(years) == 1 and years[0] == period[1]
            and period[1] - period[0] == 1 and "同比" in text)


def _candidates(evidence):
    """Sentence offsets refer to original text, including PDF line breaks."""
    cards, seen = [], set()
    stats = dict(text_sources=0, scanned_sources=0, candidate_limit_reached=False, text_truncated=False)
    sources = [e for e in evidence if e.get('kind') == 'text' and e.get('text', '').strip()]
    stats['text_sources'] = len(sources)
    for source in sources:
        if len(cards) >= MAX_CANDIDATES:
            stats['candidate_limit_reached'] = True
            break
        stats['scanned_sources'] += 1
        original = source['text']
        text = original[:20000]
        stats['text_truncated'] |= len(original) > len(text)
        for sentence in _SENTENCE.finditer(text):
            quote = sentence.group().strip()
            normalized = _compact(quote)
            matched = [kind for kind, pattern in _RULES if pattern.search(normalized)]
            if not matched:
                continue
            # An intensity-qualified amount is not an assertion of total emissions.
            if (not re.search(r"总量|总排放|绝对", normalized)
                    and re.search(r"单位|每辆|每台|每吨|强度|密度", normalized)):
                matched = [k for k in matched if k != 'absolute_reduction']
            start = sentence.start() + len(sentence.group()) - len(sentence.group().lstrip())
            for kind in matched:
                key = (source.get('report_id'), source.get('pdf_page'), normalized, kind)
                if key in seen:
                    continue
                seen.add(key)
                # Long paragraphs lack a reliably isolated assertion; no contradiction inference.
                truncated = len(quote) > 600
                offset = 0
                if truncated:
                    match = next(pattern for name, pattern in _RULES if name == kind).search(normalized)
                    positions = [i for i, char in enumerate(quote) for _ in _compact(char)]
                    offset = max(0, positions[match.start()] - 200)
                excerpt = quote[offset:offset + 600]
                cards.append(dict(
                    claim_id='claim_' + hashlib.sha256(
                        f"{VERSION}:{source['evidence_id']}:{start}:{kind}".encode()).hexdigest()[:24],
                    claim_type=kind, claim_type_label=_CLAIM_LABELS[kind], quote=excerpt,
                    quote_start=start + offset, quote_end=start + offset + len(excerpt),
                    context_truncated=truncated, report_id=source['report_id'],
                    pdf_page=source.get('pdf_page'), evidence_id=source['evidence_id'],
                    normalized=normalized,
                ))
                if len(cards) >= MAX_CANDIDATES:
                    stats['candidate_limit_reached'] = True
                    break
            if len(cards) >= MAX_CANDIDATES:
                break
    return cards, stats


def screen_green_claims(evidence, financial_insights, records):
    """Only validated financial-insight trends can act as counter-evidence."""
    raw, coverage = _candidates(evidence)
    by_id = {r['record_id']: r for r in records if r.get('record_id')}
    findings = []
    for claim in raw:
        text = claim.pop('normalized')
        kind = claim['claim_type']
        status = 'evidence_insufficient'
        reason = '尚未将声明与同主体、同期间、同边界的已确认指标完整对应，不能据此认定声明不实。'
        alternative = '可能存在声明对象、年度、排放范围或组织边界差异，需要查阅完整上下文。'
        next_step = '核对声明主体、起止年度、组织与排放范围，再定位对应指标及核算依据。'
        needed = ['完整声明及相关脚注', '同主体、同期间和同边界的指标及方法说明']
        support = []
        if _OTHER.search(text) or _NEGATION.search(text) or not _self_statement(text) or claim['context_truncated']:
            status = 'context_review'
            reason = '文本含第三方、示例、否定或不完整语境，或尚未明确本企业主体；不作为企业已实现的环境成果。'
            next_step = '先人工确认这是否为企业对自身成果的声明，保留前后文，不将关键词命中视为风险证据。'
        elif _FUTURE.search(text):
            status = 'target_review'
            reason = '声明处于未来目标或承诺语境，不能作为已实现成果与本期排放直接对照。'
            alternative = '目标尚未到期或仍在实施，不代表企业已经违背承诺。'
            next_step = '对齐同一目标的基准、范围、期限和进度，核对项目、投资、资金来源与实施里程碑。'
            needed = ['同一目标的基准与进展', '项目计划、投资额、资金来源及实施里程碑']
        elif kind == 'net_zero':
            status = 'scope_review'
            reason = '零碳或碳中和声明需核对对象、期间、核算边界、残余排放、抵消及核证；关键词或正排放值均不足以直接否定声明。'
            alternative = '声明可能仅涉及特定产品或场所，也可能使用抵消，不能与集团毛排放直接等同。'
            next_step = '查阅相关核证全文，核对适用对象、有效期间、残余排放及抵消来源，避免只凭证书标题判断。'
            needed = ['对象、期间与核算边界', '残余排放和抵消记录', '核证声明及覆盖范围']
        elif kind in ('broad_green', 'general_reduction'):
            status = 'scope_review'
            reason = '综合性绿色表述需要明确评价对象和维度，局部碳指标或披露分不能支持整体绿色程度结论。'
            alternative = '该表述可能是战略方向或仅指局部业务，应先核对完整语境。'
            next_step = '明确是企业、产品还是场所，并按重要环境影响核对依据；不从局部改善推出整体绿色。'
        elif re.search(r"剥离|出售|统计边界|核算边界|并表范围|组织边界|统计范围|重述", text):
            status = 'boundary_review'
            reason = '减排表述同时涉及边界或资产变化，应区分运营减排与范围调整，不能仅凭总量下降判断实际改善。'
            alternative = '企业可能已作合理重述或充分说明边界影响，应核对后再判断。'
            next_step = '核对调整前后范围、可比重述及变动贡献；保留企业已经提供的解释。'
            needed = ['边界或资产变化说明', '可比重述和变化贡献分解']
        elif not _LIMITED.search(text) and (kind == 'all_scopes_reduction' or (
                _SCOPE12.search(text) and not re.search(r'范围(?:3|三)|scope3', text))):
            metrics = {'E01', 'E03'} if kind == 'all_scopes_reduction' else {'E02' if kind == 'intensity_reduction' else 'E01'}
            if kind == 'all_scopes_reduction' and not re.search(r'碳|温室气体', text):
                metrics = set()
            support = [t for t in financial_insights['trends'] if t['metric_id'] in metrics
                       and _period_matches(text, t['period'])
                       and by_id.get(t['record_ids'][1], {}).get('report_id') == claim['report_id']]
            counter = [t for t in support if t['direction'] in ('increase', 'stable')]
            if counter:
                status = 'potential_inconsistency'
                support = counter
                names = '；'.join(t['title'] for t in counter)
                reason = f'原文呈现下降表述，但同报告、同期间的已复核比较显示：{names}。这是待核查的不一致线索，仍须确认声明与指标的组织边界完全对应。'
                alternative = '可能存在组织边界、指标定义、重述或原文解析差异；也需核对是否遗漏限定条件。'
                next_step = '对照声明原页、比较输入及脚注，核对主体和范围，向资料提供方索取差异解释；确认前不认定漂绿。'
            elif support and kind != 'all_scopes_reduction':
                status = 'direction_consistent'
                reason = '已确认可比指标与声明的下降方向一致；尚未核实声明幅度、组织边界及全部限定条件，不代表声明已获全面验证。'
        findings.append(dict(
            **claim, status=status, status_label=_LABELS[status], review_state='needs_review',
            reason=reason, alternative_explanation=alternative, next_step=next_step,
            required_materials=needed,
            supporting_comparison_ids=[t['comparison_id'] for t in support],
            supporting_record_ids=sorted({rid for t in support for rid in t['record_ids']}),
            evidence_ids=sorted({claim['evidence_id']} | {eid for t in support for eid in t['evidence_ids']}),
        ))
    counts = {status: sum(c['status'] == status for c in findings) for status in _LABELS}
    rank = {key: i for i, key in enumerate(_LABELS)}
    findings.sort(key=lambda c: rank[c['status']])
    coverage.update(candidate_count=len(raw), displayed_count=min(len(findings), MAX_CARDS),
                    display_truncated=len(findings) > MAX_CARDS)
    return dict(
        version=VERSION, revision=financial_insights['revision'], status_counts=counts,
        summary=('尚无可扫描的正文证据，暂无法核查绿色声明' if not coverage['text_sources'] else
                 '发现待核查的声明与指标不一致线索' if counts['potential_inconsistency'] else
                 '已识别待核查的环保声明，需结合原文核对支持依据' if findings else '当前已解析文本未检出规则覆盖的绿色声明'),
        findings=findings[:MAX_CARDS], coverage=coverage,
        limitations=[
            '本功能为报告内部、中文规则筛查；候选声明和风险线索均需人工核查，不作漂绿或违法认定。',
            '仅扫描本任务已解析的正文证据；图像、未解析页、跨句语义、未命中措辞及外部宣传可能未覆盖，未检出不代表没有风险。',
            '支持证据待核对不等于企业没有依据；方向一致不证明声明幅度准确或企业整体绿色。',
            '未接入外部处罚、监管与核证数据库，不输出企业故意误导的判断。',
        ],
    )
