"""Controlled offline migration of historical Agent-export artifact ownership.

No model calls, no network. Requires per-artifact written evidence; defaults to
dry-run and only writes with --apply. Every attempt (including rejected ones)
is recorded to an audit JSONL file.

Evidence file format (JSON object keyed by artifact_id):
{
  "art_xxx": {"owner": "user:ankun", "evidence": "signed run audit 2026-11-29 #42"},
  "art_yyy": null
}
`null` means "no evidence" and is recorded as a rejection.
"""
import argparse
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from esg_app.artifact_ownership import migrate_agent_artifact_owner
from esg_app.config import Settings
from esg_app.main import create_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True, help='Task SQLite database path')
    parser.add_argument('--evidence', required=True, help='JSON evidence file')
    parser.add_argument('--audit-out', required=True, help='Audit JSONL path (append)')
    parser.add_argument('--apply', action='store_true',
                        help='Actually write; without it only simulates/report rejects')
    args = parser.parse_args()
    os.umask(0o077)
    source = Path(args.db).resolve()
    if not source.is_file():
        parser.exit(2, 'Source database must already exist\n')
    audit_destination = Path(args.audit_out).resolve()
    artifact_root = source.parent / 'artifacts'
    if (audit_destination in (source, Path(args.evidence).resolve(), artifact_root)
            or artifact_root in audit_destination.parents):
        parser.exit(2, 'Audit output must not overwrite database or evidence\n')

    mapping = json.loads(Path(args.evidence).read_text(encoding='utf-8'))
    if not isinstance(mapping, dict) or not mapping:
        parser.exit(2, 'Evidence file must be a non-empty JSON object\n')

    if args.apply:
        app = create_app(Settings(database_path=str(source)))
        result = migrate_agent_artifact_owner(app, mapping)
        app.state.tasks.close()
        mode = 'apply'
    else:
        # Validate the real migration against a private snapshot, never initialize the source.
        with tempfile.TemporaryDirectory(prefix='artifact-owner-preview-') as folder:
            copied = Path(folder) / 'preview.sqlite3'
            with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as src, sqlite3.connect(copied) as dst:
                src.backup(dst)
            app = create_app(Settings(database_path=str(copied)))
            app.state.artifacts.root = source.parent / 'artifacts'
            result = migrate_agent_artifact_owner(app, mapping)
            app.state.tasks.close()
            result['would_migrate'] = result['migrated']
            result['migrated'] = []
        mode = 'dry-run'

    audit = {
        'at': datetime.now(timezone.utc).isoformat(),
        'mode': mode,
        'db': str(Path(args.db).resolve()),
        'evidence_file': str(Path(args.evidence).resolve()),
        'artifact_count': len(mapping),
        'result': result,
    }
    audit_path = Path(args.audit_out)
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    outcomes = {x: 'migrated' for x in result['migrated']}
    outcomes.update({x: 'would_migrate' for x in result.get('would_migrate', [])})
    outcomes.update({x: 'already_migrated' for x in result.get('already_migrated', [])})
    outcomes.update({x['artifact_id']: x['reason'] for x in result['rejected']})
    with audit_path.open('a', encoding='utf-8') as fh:
        for artifact_id in mapping:
            fh.write(json.dumps({**audit, 'artifact_id': artifact_id,
                                 'outcome': outcomes[artifact_id]}, ensure_ascii=False) + '\n')
    print(json.dumps(audit, ensure_ascii=False, indent=2))
    return 1 if result['rejected'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
