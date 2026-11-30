"""Evidence-bound carbon goal catalogue and explicit user dialogue selection."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from uuid import UUID

from .parse_repository import bound_reports, read_business, save_business
from .parse_service import ParseError
from .review_dispositions import can_review

MAX_CANDIDATES = 20
_YEAR = r'(?:19|20)\d{2}年'
_BODY = r'[^。；;]{0,160}?'
_PATTERNS = [
    re.compile(r'(?:相比|相较于?|较|以)' + _YEAR + _BODY + r'(?:降低|减少|下降)' + r'[^。；;]{0,30}?\d+(?:\.\d+)?[%％]'),
    re.compile(r'(?:力争|承诺|计划)?(?:到|于|至)?20\d{2}年(?:前)?(?:实现|达到|达成)(?:(?!20\d{2}年)[^。；;]){0,80}?(?:碳中和|净零(?:排放)?)'),
    re.compile(r'(?:到|于|至)?20\d{2}年(?:(?!20\d{2}年)[^。；;]){0,120}?(?:降低|减少|下降)[^。；;]{0,30}?\d+(?:\.\d+)?[%％]'),
    re.compile(r'\bby\s+20\d{2}[^.;\n]{0,180}(?:net[ -]?zero|carbon neutral|\d+(?:\.\d+)?%)', re.I),
]


def _source_rows(db, task_id):
    row = db.execute('SELECT results FROM tasks WHERE task_id=?', (task_id,)).fetchone()
    if not row:
        return []
    reports = set(bound_reports(json.loads(row[0])))
    return [r for r in db.execute('SELECT report_id,hash,version,evidence FROM task_parses WHERE task_id=? ORDER BY report_id', (task_id,)) if r[0] in reports]


def source_fingerprint(db, task_id):
    rows = [(rid, digest, version, hashlib.sha256(raw.encode()).hexdigest()) for rid, digest, version, raw in _source_rows(db, task_id)]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def catalogue(db, task_id):
    candidates, seen = [], set()
    task = db.execute('SELECT results FROM tasks WHERE task_id=?',(task_id,)).fetchone()
    report_years = {r['report_id']:r.get('report_year') for r in json.loads(task[0]).get('reports',[])} if task else {}
    for rid, _, _, raw in _source_rows(db, task_id):
        for evidence in json.loads(raw):
            if evidence.get('report_id') != rid or evidence.get('kind') != 'text':
                continue
            original = evidence.get('text', '')
            positions = [i for i, c in enumerate(original) if not c.isspace()]
            compact = ''.join(original[i] for i in positions)
            occupied = []
            for pattern in _PATTERNS:
                text = original if pattern.flags & re.I else compact
                for match in pattern.finditer(text):
                    if not re.search(r'碳|温室气体|emission|carbon|net[ -]?zero', match.group(), re.I):
                        continue
                    context = text[max(0,match.start()-20):match.end()]
                    years = [int(y) for y in re.findall(r'(?:19|20)\d{2}',match.group())]
                    report_year = report_years.get(rid)
                    if not re.search(r'目标|力争|承诺|计划|到|至|\bby\b',context,re.I) and not (type(report_year) is int and years and max(years)>report_year):
                        continue
                    start, end = match.span()
                    if text is compact:
                        start, end = positions[start], positions[end-1]+1
                    if any(start < b and end > a for a, b in occupied):
                        continue
                    quote = original[start:end]
                    # The full quote is untrusted report text, never a host instruction.
                    if len(quote) > 800:
                        continue
                    identity = hashlib.sha256(json.dumps([rid, evidence['evidence_id'], quote], ensure_ascii=False).encode()).hexdigest()[:24]
                    key = re.sub(r'\s+', '', quote)
                    if key in seen:
                        continue
                    occupied.append((start,end));seen.add(key)
                    candidates.append(dict(candidate_id='target_'+identity, report_id=rid,
                        evidence_ids=[evidence['evidence_id']], pdf_page=evidence['pdf_page'], quote=quote))
    candidates.sort(key=lambda c: (c['report_id'], c['pdf_page'], c['candidate_id']))
    return candidates[:MAX_CANDIDATES]


def current_selection(db, task_id, state):
    selected = state.get('target_selection')
    if not selected or selected.get('source_fingerprint') != source_fingerprint(db, task_id):
        return None
    return selected


def dialogue(app, task_id, actor, key, body):
    repo = app.state.tasks
    with repo.transaction() as db:
        row = db.execute('SELECT revision,results FROM tasks WHERE task_id=?', (task_id,)).fetchone()
        if not row:
            raise ParseError('NOT_FOUND',404,'任务不存在。')
        if not can_review(json.loads(row[1]), actor):
            raise ParseError('FORBIDDEN',403,'无权操作此任务。')
        if not isinstance(body,dict) or set(body) != {'expected_revision','message'} or type(body['expected_revision']) is not int or not isinstance(body['message'],str) or len(body['message']) > 200:
            raise ParseError('INVALID_INPUT',422,'请提交当前版本和明确的目标选择消息。')
        try:
            UUID(key)
        except (ValueError,TypeError,AttributeError):
            raise ParseError('INVALID_INPUT',422,'请求标识无效，请刷新页面后重试。') from None
        digest = hashlib.sha256(json.dumps(body,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        identity = 'user:'+actor
        old = app.state.write_service.replay(db,identity,task_id,'select_target',key,digest)
        if old:
            return old
        revision = row[0]
        if revision != body['expected_revision']:
            raise ParseError('REVISION_CONFLICT',409,'任务已更新，请刷新后核对目标编号。',task_id,revision)
        if db.execute('SELECT 1 FROM agent_run_claims WHERE task_id=?',(task_id,)).fetchone():
            raise ParseError('RUN_BUSY',409,'分析仍在运行，请结束后再选择目标。',task_id,revision)
        message = re.fullmatch(r'\s*(?:选择|选定)(?:目标\s*|第\s*)([1-9]\d?)(?:\s*个目标)?\s*[。！!]?\s*',body['message'])
        candidates = catalogue(db,task_id)
        if not message or not 1 <= int(message[1]) <= len(candidates):
            raise ParseError('INVALID_INPUT',422,'请输入候选列表中的明确编号，例如选择目标1；本次没有修改目标。',task_id,revision)
        chosen = candidates[int(message[1])-1]
        state = read_business(db,task_id)
        previous = state.get('target_selection')
        selected = dict(chosen, actor=actor, selected_at=datetime.now(timezone.utc).isoformat(),
                        source_fingerprint=source_fingerprint(db,task_id))
        if previous and previous['candidate_id'] == selected['candidate_id'] and previous['source_fingerprint'] == selected['source_fingerprint']:
            selected = previous
        else:
            old_checks = [dict(c) for c in state['checks'] if c['check_id'].startswith('T')]
            state.setdefault('target_selection_events',[]).append(dict(actor=actor,message=body['message'],at=selected['selected_at'],
                revision=revision+1,before=previous,after=selected,previous_checks=old_checks))
            for check in state['checks']:
                if check['check_id'].startswith('T'):
                    check.update(status='unknown',review_state='unreviewed',origin='model',target_key=selected['candidate_id'],
                        revision=revision+1,evidence_ids=list(selected['evidence_ids']),reason='核心目标已选定或切换，请按同一目标重新核查。',missing_information=['该目标对应子条件的原文证据待核查'])
            state['target_selection'] = selected
            state.pop('score',None)
            revision += 1
            save_business(db,task_id,state)
            db.execute('UPDATE tasks SET revision=? WHERE task_id=?',(revision,task_id))
        response = dict(ok=True,data=dict(selection=selected,message='已保存当前任务的目标选择；T01—T04仍需逐项核查。',revision=revision),error=None,task_id=task_id,revision=revision)
        db.execute('INSERT INTO idempotency VALUES(?,?,?,?,?,?)',(identity,task_id,'select_target',key,digest,json.dumps(response)))
        return response
