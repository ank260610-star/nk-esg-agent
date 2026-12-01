"""Presentation-only next actions; existing human-review rules remain authoritative."""
from .review_dispositions import review_complete, visible_dispositions
from .rules_registry import ALL_CHECK_IDS


def build_review_workflow(state, records, checks, task, artifacts, latest, runner_available, candidates):
    pending_metrics = [r for r in records if not review_complete(state,r,'metric')]
    pending_checks = [c for c in checks if not c.get('is_current',True) or not review_complete(state,c,'check')]
    required = {(f'E0{i}',year) for year in task.get('selected_years',[]) for i in range(1,7)}
    slots = {(r.get('metric_id'),r.get('metric_year')) for r in records}
    metric_missing = len(required-slots)
    check_missing = len(set(ALL_CHECK_IDS)-{c['check_id'] for c in checks})
    status = latest.status.value if latest else ''
    dispositions = visible_dispositions(state)
    flow = dict(metrics=dict(pending=len(pending_metrics),total=len(records)+metric_missing,missing=metric_missing),
                checks=dict(pending=len(pending_checks),total=len(ALL_CHECK_IDS),missing=check_missing),
                has_limitations=any(d['decision']=='insufficient_evidence' for d in dispositions),
                metric_completed=[r['record_id'] for r in records if r not in pending_metrics],primary=None)
    def action(stage,title,description,label=None,target=None,panel=None):
        flow.update(stage=stage,title=title,description=description)
        if target:
            flow['primary']=dict(label=label,target=target,panel=panel)
        return flow
    if status in ('queued','running'):
        return action('running','正在分析，先等待本轮结束','可以查看原件；运行退出前暂不提交人工复核。')
    if status == 'waiting_budget':
        return action('budget','先核对费用与剩余额度','本轮停在费用检查点。先核对账本及已授权额度，再决定是否继续原会话；人工复核不会调用模型。')
    if pending_metrics:
        return action('metrics','下一步：对照原件复核指标','逐项核对年份、数值、单位与范围。原文一致就确认；提取有误就修正；仍不能确定则记录资料不足，不需要两个入口各提交一次。',
                      '复核下一条指标','metric-review-'+pending_metrics[0]['record_id'],'metrics')
    if metric_missing or (not records and not checks):
        return action('incomplete','分析结果尚不完整','缺少指标或尚未生成分析结果；不要把空结果当作已复核。'+('查看运行入口，核对状态后再决定是否继续。' if runner_available else '当前环境不能运行模型，请交给已配置的分析环境补齐结果。'),
                      '查看分析入口','run-controls',None)
    if candidates and not state.get('target_selection') and any(c['check_id'].startswith('T') for c in pending_checks):
        return action('target','下一步：选定一个核心碳目标','先对照原件选择本任务的目标，再复核相关检查。选择目标不表示检查已满足。',
                      '查看目标候选','target-selection','questions')
    if pending_checks:
        return action('checks','下一步：复核披露检查项','指标已处理，再核对右侧的判断与原文。能够判断时保存结论；证据不足时记录缺失材料及使用限制，不能把未知当作不满足。',
                      '复核下一项检查','check-review-'+pending_checks[0]['check_id'],None)
    if check_missing:
        return action('incomplete','分析结果尚不完整','检查建议尚未齐全；请先补齐缺少的检查项，不把未生成的项目视为已通过。',
                      '查看分析入口','run-controls',None)
    current = any(a.get('is_current') and a.get('revision')==task.get('revision') for a in artifacts)
    return action('download' if current else 'export',
                  '下一步：下载并检查当前版本报告' if current else '复核已处理，下一步生成当前版本报告',
                  '核对报告中的引用、未知项和使用限制。资料不足可以完成核查，但不等于事实已证实；导出也不等于项目最终验收。',
                  '查看当前版本文件' if current else '前往生成报告','export',None)
