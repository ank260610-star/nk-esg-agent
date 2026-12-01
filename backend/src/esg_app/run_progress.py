"""Progress is saved business work, never elapsed time or model prose."""
import json
from .parse_repository import read_business, bound_reports


def run_progress(app, run):
    with app.state.tasks.transaction() as db:
        revision, raw = db.execute('SELECT revision,results FROM tasks WHERE task_id=?',(run.task_id,)).fetchone()
        metadata = json.loads(raw)
        state = read_business(db, run.task_id)
        calls = [tool for tool, in db.execute('SELECT tool FROM agent_tool_calls WHERE identity=? AND task_id=? AND ok=1 ORDER BY id',
                                             (run.token_identity or '', run.task_id))]
        if run.mode == 'question':
            steps = [dict(label='读取当前任务', done=int('get_task_results' in calls),total=1),
                     dict(label='生成回答',done=int(run.status.value=='completed'),total=1)]
        else:
            report_ids = set(bound_reports(metadata))
            parsed = {rid for rid, raw_summary in db.execute('SELECT report_id,summary FROM task_parses WHERE task_id=?',(run.task_id,))
                      if json.loads(raw_summary).get('status') == 'parsed'}
            years = metadata.get('task',metadata).get('selected_years',[])
            required = {(f'E0{i}', y) for i in range(1,7) for y in years}
            records = {(r.get('metric_id'),r.get('metric_year')) for r in state['records'] if r.get('is_current')}
            from .rules_registry import ALL_CHECK_IDS
            check_ids = {c['check_id'] for c in state['checks'] if c.get('is_current')}
            from .review_dispositions import effective_checks
            score_current = (state.get('score') or {}).get('revision') == revision and effective_checks(state,state['checks']) == state['checks']
            exported = any(json.loads(raw)['revision']==revision for raw, in db.execute('SELECT metadata FROM artifacts WHERE task_id=?',(run.task_id,)))
            steps = [dict(label='报告解析',done=len(report_ids & parsed),total=len(report_ids)),
                     dict(label='指标提取',done=len(required & records),total=len(required)),
                     dict(label='检查建议',done=len(set(ALL_CHECK_IDS) & check_ids),total=len(ALL_CHECK_IDS)),
                     dict(label='当前版本评分',done=int(score_current),total=1),
                     dict(label='当前版本导出',done=int(exported),total=1)]
    for step in steps:
        step['complete'] = step['total'] > 0 and step['done'] == step['total']
    completed = sum(s['complete'] for s in steps)
    labels = {'get_task_results':'读取任务','get_rulebook':'读取规则','parse_report':'解析报告','extract_metrics':'提取指标',
              'search_evidence':'检索证据','validate_metrics':'校验指标','compare_years':'跨年比较','save_check_proposals':'保存检查建议',
              'calculate_score':'计算评分','export_analysis':'生成导出'}
    return dict(completed=completed,total=len(steps),steps=steps,
                last_action=labels.get(calls[-1], '读取任务') if calls else None,
                note='按当前版本已保存的数据统计；未知记录也可能已处理，不代表人工复核完成。模型等待时间不计入进度。')
