"""服务端可信的 Agent 导出归属：绑定、解析与证据限定迁移。

原则：
- owner 只能来自服务端已认证运行发起人（run.owner），不接受模型/请求参数指定；
- 无可信证据时不退化为 local_user，而是落到不可下载的哨兵身份；
- 历史迁移必须有逐条证据、限定具体记录、幂等、内容哈希不变，并留审计。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

# 无证据产物的归属哨兵：刻意不以 "user:" 开头。
# 下载侧用 'user:' + actor 比对，因此任何 X-User 值都无法匹配本哨兵，
# 包括客户端伪造 X-User: __unresolved__ 的尝试——产物始终 404。
UNRESOLVED_OWNER = "__unresolved__!no-owner"


def ensure_tables(db) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS agent_token_owners("
        "identity TEXT PRIMARY KEY, owner TEXT NOT NULL, bound_at TEXT NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS artifact_owner_migrations("
        "artifact_id TEXT PRIMARY KEY, from_owner TEXT, to_owner TEXT, "
        "evidence TEXT NOT NULL, sha256 TEXT NOT NULL, migrated_at TEXT NOT NULL)"
    )


def bind_agent_token_owner(db, token_identity: str, owner: str) -> None:
    """签发 Agent 令牌时，把该令牌与服务端的已认证运行发起人绑定。"""
    if not isinstance(owner, str) or not owner.startswith("user:") or len(owner) <= 5:
        raise ValueError("owner must be a resolved user identity")
    task = db.execute('SELECT t.results FROM tokens k JOIN tasks t ON t.task_id=k.task_id WHERE k.identity=?',
                      (token_identity,)).fetchone()
    from .review_dispositions import can_review
    if task is None or not can_review(json.loads(task[0]), owner[5:]):
        raise ValueError('owner must be authorized for the issued token task')
    ensure_tables(db)
    row = db.execute(
        "SELECT owner FROM agent_token_owners WHERE identity=?", (token_identity,)
    ).fetchone()
    if row is not None and row[0] != owner:
        raise ValueError("agent token owner binding conflict")
    db.execute(
        "INSERT OR IGNORE INTO agent_token_owners VALUES(?,?,?)",
        (token_identity, owner, datetime.now(timezone.utc).isoformat()),
    )


def resolve_agent_owner(db, token_identity: str, task_id: str) -> str:
    """解析 Agent 导出的可下载主体；只信服务端绑定，不信请求参数。"""
    ensure_tables(db)
    row = db.execute(
        'SELECT o.owner,t.results FROM agent_token_owners o '
        'JOIN tokens k ON k.identity=o.identity JOIN tasks t ON t.task_id=k.task_id '
        'WHERE o.identity=? AND k.task_id=?', (token_identity, task_id)
    ).fetchone()
    if row is None:
        return UNRESOLVED_OWNER
    from .review_dispositions import can_review
    return row[0] if can_review(json.loads(row[1]), row[0][5:]) else UNRESOLVED_OWNER


def migrate_agent_artifact_owner(app, mapping: dict) -> dict:
    """证据限定的历史归属迁移；无证据/冲突/哈希不符拒绝，同一映射幂等。

    mapping: {artifact_id: None | {"owner": "user:x", "evidence": "..."}}
    """
    import hashlib
    repo = app.state.tasks
    store = app.state.artifacts
    # 先在事务外读取内容与元数据快照（ArtifactStore 内部各自开短事务）。
    snapshot = {}
    for artifact_id in mapping:
        # Compare persisted metadata, not get_meta's dynamically computed is_current.
        with repo.transaction() as db:
            row = db.execute('SELECT metadata FROM artifacts WHERE artifact_id=?', (artifact_id,)).fetchone()
        meta = json.loads(row[0]) if row else None
        content = store.get_content(artifact_id)
        digest = hashlib.sha256(content).hexdigest() if content is not None else None
        snapshot[artifact_id] = (meta, digest)
    migrated, rejected, already_migrated = [], [], []
    with repo.transaction() as db:
        ensure_tables(db)
        for artifact_id, spec in mapping.items():
            row = db.execute(
                "SELECT task_id,metadata FROM artifacts WHERE artifact_id=?", (artifact_id,)
            ).fetchone()
            if row is None:
                rejected.append({"artifact_id": artifact_id, "reason": "not_found"})
                continue
            if not isinstance(spec, dict):
                rejected.append({"artifact_id": artifact_id, "reason": "no_evidence"})
                continue
            owner, evidence = spec.get("owner"), spec.get("evidence")
            if (not isinstance(owner, str) or not owner.startswith("user:")
                    or len(owner) <= 5 or not isinstance(evidence, str) or not evidence.strip()):
                rejected.append({"artifact_id": artifact_id, "reason": "invalid_evidence"})
                continue
            meta, digest = snapshot[artifact_id]
            current = json.loads(row[1])
            if meta != current:
                rejected.append({'artifact_id': artifact_id, 'reason': 'metadata_changed'})
                continue
            # Recheck bytes in the write transaction without nested repository calls.
            from pathlib import Path
            path = ((store.root / current['filename']) if store.portable else Path(current['_path'])).resolve()
            try:
                checked_digest = hashlib.sha256(path.read_bytes()).hexdigest() if store.root.resolve() in path.parents else None
            except OSError:
                checked_digest = None
            if meta is None or digest is None or meta.get("sha256") != digest or digest != checked_digest:
                rejected.append({"artifact_id": artifact_id, "reason": "hash_mismatch"})
                continue
            done = db.execute(
                'SELECT to_owner,evidence,sha256 FROM artifact_owner_migrations WHERE artifact_id=?',
                (artifact_id,)).fetchone()
            if done:
                if done == (owner, evidence.strip(), digest) and meta.get('user_identity') == owner:
                    already_migrated.append(artifact_id)
                else:
                    rejected.append({'artifact_id': artifact_id, 'reason': 'migration_conflict'})
                continue
            # Only legacy Agent exports are eligible, never an ordinary user's export.
            if meta.get('user_identity') not in ('user:local_user', UNRESOLVED_OWNER):
                rejected.append({'artifact_id': artifact_id, 'reason': 'not_legacy_agent_export'})
                continue
            is_agent_export = False
            for identity, response in db.execute(
                    "SELECT identity,response FROM idempotency WHERE task_id=? AND tool='export_analysis'", (row[0],)):
                if identity.startswith('user:'):
                    continue
                try:
                    decoded = json.loads(response)
                except (TypeError, ValueError):
                    continue
                bundle = decoded.get('data') if isinstance(decoded, dict) else None
                artifacts = bundle.get('artifacts') if isinstance(bundle, dict) else None
                if isinstance(artifacts, list) and any(isinstance(a, dict) and a.get('artifact_id') == artifact_id for a in artifacts):
                    is_agent_export = True
                    break
            if not is_agent_export:
                rejected.append({'artifact_id': artifact_id, 'reason': 'agent_provenance_missing'})
                continue
            task = db.execute('SELECT results FROM tasks WHERE task_id=?', (row[0],)).fetchone()
            from .review_dispositions import can_review
            if task is None or not can_review(json.loads(task[0]), owner[5:]):
                rejected.append({'artifact_id': artifact_id, 'reason': 'task_owner_mismatch'})
                continue
            from_owner = meta.get("user_identity")
            new_meta = dict(meta)
            new_meta["user_identity"] = owner
            db.execute(
                "UPDATE artifacts SET metadata=? WHERE artifact_id=?",
                (json.dumps(new_meta), artifact_id),
            )
            db.execute(
                "INSERT INTO artifact_owner_migrations VALUES(?,?,?,?,?,?)",
                (artifact_id, from_owner, owner, evidence.strip(), digest,
                 datetime.now(timezone.utc).isoformat()),
            )
            migrated.append(artifact_id)
    return {"migrated": migrated, "rejected": rejected, 'already_migrated': already_migrated}
