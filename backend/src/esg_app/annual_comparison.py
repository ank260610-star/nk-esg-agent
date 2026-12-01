"""Read-only, owner-scoped annual views across separately analysed PDF tasks."""
import hashlib
import json
from decimal import Decimal
from urllib.parse import quote, urlencode

from .comparison import parse_decimal
from .model_extractor import unit_identity
from .parse_repository import bound_reports, read_business
from .public_gate import owned
from .review_dispositions import prior_disposition, review_complete
from .retrieval import Evidence
from .web_presentation import METRIC_NAMES, evidence_view

MAX_TASKS = 20


def _entry(record, state, tid, revision, report, evidence):
    value = parse_decimal(record.get('value'))
    unit = record.get('canonical_unit') or ''
    disposition = prior_disposition(state, record, 'metric')
    restricted = bool(disposition and disposition['decision'] in ('insufficient_evidence', 'reopen'))
    ids = record.get('evidence_ids') or []
    grounded = bool(ids) and all(eid in evidence and evidence[eid].report_id == record['report_id']
                                  and evidence[eid].column_year in (None,record['metric_year']) for eid in ids)
    eligible = (record.get('status') == 'extracted' and value is not None and value.is_finite()
                and bool(unit.strip()) and grounded and not restricted and record.get('usable_for_scoring') is not False)
    confirmed = record.get('review_state') == 'confirmed' and review_complete(state, record, 'metric') and not restricted
    status = ('资料不足／限制未解除' if restricted else '证据待补齐' if not grounded else
              '已复核' if confirmed else '待复核')
    return dict(record_id=record['record_id'], value=record.get('value'), unit=unit, number=value,
                raw_value=record.get('raw_value'), raw_unit=record.get('raw_unit'), status=record.get('status'),
                review_label=status, confirmed=confirmed, eligible=eligible, boundary=record.get('boundary_text') or '范围待核对',
                boundary_key=record.get('boundary_key'), report_id=record['report_id'], report_year=report.get('report_year'),
                report_sha256=report.get('sha256'), revision=revision, task_id=tid,
                task_url='/?'+urlencode({'task_id':tid}),
                pdf_url='/api/reports/'+quote(record['report_id'],safe='')+'/pdf#page=1',
                evidence=[evidence_view(evidence[eid]) for eid in ids if eid in evidence and evidence[eid].report_id == record['report_id']][:3])


def _chart(metric, unit, cells, years):
    points = [cell['point'] for cell in cells if cell.get('point') and cell['point']['unit_key'] == unit]
    if not points:
        return None
    low = min([Decimal(0)]+[p['number'] for p in points])
    high = max([Decimal(0)]+[p['number'] for p in points])
    if low == high:
        high = low + 1
    def y(value):
        return round(float((high-value)/(high-low)*145+30), 3)
    baseline = y(Decimal(0))
    bars = []
    for i, year in enumerate(years):
        point = next((p for p in points if p['year'] == year), None)
        bar = dict(year=year, x=52+i*76, label_x=69+i*76, missing=point is None)
        if point:
            position = y(point['number'])
            bar.update(y=min(baseline,position), height=round(abs(position-baseline),3), label_y=max(15,min(193,position-7 if point['number']>=0 else position+15)),
                       value=point['value'], label=point['value'] if len(point['value'])<=16 else f"{point['number']:.4E}",
                       confirmed=point['confirmed'], zero=point['number']==0)
        bars.append(bar)
    return dict(id='annual_'+hashlib.sha256((metric+'\0'+unit).encode()).hexdigest()[:16],
                metric_id=metric, title=METRIC_NAMES[metric], unit=points[0]['unit'],
                bars=bars, baseline=baseline, width=max(440,76*len(years)+80),
                high_label=str(high) if len(str(high))<=12 else f'{high:.3E}',
                low_label=str(low) if len(str(low))<=12 else f'{low:.3E}')


def annual_comparison(app, actor, task_id, selected_ids=None):
    empty = dict(available=[], selected_ids=[], selection_explicit=selected_ids is not None, years=[], rows=[], charts=[], company_name='', limited=False)
    repo = app.state.tasks
    with repo.transaction() as db:
        task = db.execute('SELECT results FROM tasks WHERE task_id=?',(task_id,)).fetchone()
        if not task:
            return empty
        metadata = json.loads(task[0])
        company = metadata.get('task',{}).get('company_id')
        if not company or not owned(metadata, actor):
            return empty
        sources = []
        for tid, revision, raw in db.execute('SELECT task_id,revision,results FROM tasks ORDER BY rowid DESC').fetchall():
            item = json.loads(raw)
            if not owned(item, actor) or item.get('task',{}).get('company_id') != company:
                continue
            ids = set(bound_reports(item))
            reports = {r['report_id']:r for r in item.get('reports',[]) if r.get('report_id') in ids and r.get('company_id')==company}
            if reports:
                sources.append((tid,revision,item,reports))
        allowed = {s[0] for s in sources}
        if selected_ids is not None and (len(selected_ids)>MAX_TASKS or len(set(selected_ids))!=len(selected_ids) or not set(selected_ids)<=allowed):
            raise ValueError('请选择当前企业下有权访问的报告任务，每次最多20个。')
        selected = set(selected_ids if selected_ids is not None else [s[0] for s in sources[:MAX_TASKS]])
        available = [dict(task_id=tid, revision=revision, years=sorted({r['report_year'] for r in reports.values()}),
                          selected=tid in selected, task_url='/?'+urlencode({'task_id':tid})) for tid,revision,_,reports in sources]
        entries, years = {}, set()
        for tid, revision, item, reports in sources:
            if tid not in selected:
                continue
            chosen_years = {y for y in item.get('task',{}).get('selected_years',[]) if type(y)is int and 1900<=y<=2100}
            years.update(chosen_years)
            parsed = [Evidence(**e) for rid,raw_ev in db.execute('SELECT report_id,evidence FROM task_parses WHERE task_id=?',(tid,))
                      if rid in reports for e in json.loads(raw_ev) if e.get('report_id') in reports]
            parsed_reports = {e.report_id for e in parsed}
            evidence = {e.evidence_id:e for e in parsed if e.report_id in reports}
            evidence.update({e.evidence_id:e for e in app.state.evidence.items if e.report_id in reports and e.report_id not in parsed_reports})
            state = read_business(db,tid)
            for r in state['records']:
                if (r.get('is_current') and r.get('metric_id') in METRIC_NAMES and r.get('metric_year') in chosen_years
                        and r.get('report_id') in reports):
                    entries.setdefault((r['metric_id'],r['metric_year']),[]).append(_entry(r,state,tid,revision,reports[r['report_id']],evidence))
    years = sorted(years)
    rows, charts = [], []
    for metric in METRIC_NAMES:
        cells = []
        for year in years:
            values = entries.get((metric,year),[])
            # Equal numbers are not merged if disclosure state, unit or boundary differs.
            signatures = {(r['status'], r['number'], unit_identity(r['unit']), r['boundary_key'] or r['boundary']) for r in values}
            conflict = len(signatures)>1 or any(r['status']=='conflict' for r in values)
            point = None
            if values and not conflict and all(r['eligible'] for r in values):
                first = values[0]
                point = dict(year=year, number=first['number'], value=first['value'], unit=first['unit'],
                             unit_key=unit_identity(first['unit']), confirmed=all(r['confirmed'] for r in values))
            cells.append(dict(year=year,entries=values[:5],extra=max(0,len(values)-5),conflict=conflict,point=point))
        rows.append(dict(metric_id=metric,title=METRIC_NAMES[metric],cells=cells))
        units = sorted({c['point']['unit_key'] for c in cells if c['point']})
        charts.extend(_chart(metric,unit,cells,years) for unit in units)
    name = next((r.get('company_name','') for _,_,_,rs in sources for r in rs.values()),'')
    return dict(available=available, selected_ids=sorted(selected), selection_explicit=selected_ids is not None,
                years=years,rows=rows,charts=charts,company_name=name,limited=selected_ids is None and len(sources)>MAX_TASKS)
