"""Authenticated PDF registration; upload retries create exactly one owned task."""
import hashlib
import json
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from .parse_service import MAX_BYTES, MAX_PAGES, ParseError
from .reports import ReportError, ReportMetadata, register_report

MAX_UPLOAD_BODY = MAX_BYTES + 65_536


def create_uploaded_task(app, actor, key, fields, data):
    try:
        UUID(key)
        if set(fields) != {'company_name', 'report_year', 'years'}:
            raise ValueError()
        name = fields['company_name'].strip()
        year = int(fields['report_year'])
        years = [int(x) for x in re.split(r'[,，\s]+', fields['years'].strip())]
        if (not 1 <= len(name) <= 200 or not 1900 <= year <= 2100
                or not 1 <= len(years) <= 2 or len(set(years)) != len(years)
                or any(not 1900 <= x <= year for x in years)):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ParseError('INVALID_INPUT', 422, 'Provide company, report year, one or two distinct metric years, and a UUID Idempotency-Key') from None
    if len(data) > MAX_BYTES:
        raise ParseError('FILE_TOO_LARGE', 413, 'PDF exceeds 50 MiB')
    years.sort()
    digest = hashlib.sha256(data).hexdigest()
    fingerprint = hashlib.sha256(json.dumps([name, year, years, digest], ensure_ascii=False).encode()).hexdigest()
    repo = app.state.tasks

    def replay(db):
        row = db.execute('SELECT request_hash,response FROM report_uploads WHERE identity=? AND key=?',
                         ('user:' + actor, key)).fetchone()
        if row:
            if row[0] != fingerprint:
                raise ParseError('IDEMPOTENCY_CONFLICT', 409, 'Upload key was used for another request')
            return json.loads(row[1])

    with repo.transaction() as db:
        previous = replay(db)
        if previous:
            return previous
    root = app.state.artifacts.root.parent.resolve()
    company_id = 'company_' + hashlib.sha256((actor + '\0' + name).encode()).hexdigest()[:24]
    metadata = ReportMetadata(company_id, name, year)
    destination = None
    committed = False
    try:
        # Per-upload staging avoids sharing a mutable PDF index across users/processes.
        with tempfile.TemporaryDirectory(prefix='upload-', dir=root) as folder:
            try:
                registered = register_report(data, metadata, folder)
            except ReportError as exc:
                raise ParseError(exc.code, 422, exc.message) from None
            if not 1 <= registered.page_count <= MAX_PAGES:
                raise ParseError('PAGE_LIMIT', 413, 'PDF must contain 1 to 300 pages')
            report = registered.to_dict()
            staged = Path(folder) / (report['report_id'] + '.pdf')
            report_id = 'rpt_' + uuid4().hex
            report.update(report_id=report_id, parser_version=None)
            for issue in report['issues']:
                issue['report_id'] = report_id
            task_id = 'task_' + uuid4().hex
            now = datetime.now(timezone.utc).isoformat()
            task = dict(task_id=task_id, company_id=company_id, report_ids=[report_id],
                        selected_years=years, rule_version=app.state.rulebook['rule_version'],
                        stage='registered', revision=0, created_at=now, updated_at=now, error=None)
            response = dict(ok=True, data=dict(task_id=task_id, report_id=report_id, revision=0,
                            task_url='/?task_id=' + task_id, issues=report['issues']),
                            error=None, task_id=task_id, revision=0)
            with repo.transaction() as db:
                previous = replay(db)
                if previous:
                    return previous
                destination = root / (report_id + '.pdf')
                staged.chmod(0o600)
                staged.rename(destination)
                db.execute('INSERT INTO reports VALUES(?,?)', (report_id, str(destination)))
                db.execute('INSERT INTO tasks VALUES(?,?,?)',
                           (task_id, 0, json.dumps(dict(owner=actor, task=task, reports=[report]))))
                db.execute('INSERT INTO report_uploads VALUES(?,?,?,?)',
                           ('user:' + actor, key, fingerprint, json.dumps(response)))
            committed = True
            return response
    finally:
        if destination is not None and not committed:
            destination.unlink(missing_ok=True)
