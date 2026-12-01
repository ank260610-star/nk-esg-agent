"""AgentRun 状态机：SDK 异常/无结果绝不标 completed。"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, asdict
from enum import Enum
from threading import RLock
from contextlib import contextmanager
from copy import deepcopy


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_REVIEW = "waiting_review"
    WAITING_BUDGET = "waiting_budget"
    COMPLETED = "completed"
    COMPLETED_WITH_LIMITATIONS = "completed_with_limitations"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class AgentRun:
    run_id: str
    task_id: str
    session_id: str
    status: RunStatus = RunStatus.QUEUED
    error: str | None = None
    answer: str | None = None
    revision: int | None = None
    owner: str | None = None
    mode: str = "full_evaluation"
    cancel_requested: bool = False
    token_identity: str | None = None


class AgentRunStore:
    def __init__(self, repository=None) -> None:
        self.lock = RLock()
        self.repository = repository
        self._runs: dict[str, AgentRun] = {}

    @contextmanager
    def transaction(self):
        with self.lock:
            if self.repository is None:
                yield None
            else:
                with self.repository.transaction() as db:
                    yield db

    def _load(self, db, run_id):
        if db is None:
            return deepcopy(self._runs.get(run_id))
        row = db.execute('SELECT state FROM agent_runs WHERE run_id=?', (run_id,)).fetchone()
        if row is None:
            return None
        raw = json.loads(row[0])
        raw['status'] = RunStatus(raw['status'])
        return AgentRun(**raw)

    def _save(self, db, run):
        previous = self._load(db, run.run_id)
        active = (RunStatus.QUEUED, RunStatus.RUNNING)
        if previous:
            run.cancel_requested |= previous.cancel_requested
            run.token_identity = previous.token_identity or run.token_identity
            # A late worker must never resurrect a settled run or overwrite cancellation.
            if previous.status not in active:
                run.status, run.answer, run.error = previous.status, previous.answer, previous.error
            elif run.cancel_requested and run.status not in active:
                run.status, run.answer, run.error = RunStatus.CANCELLED, None, None
        if db is not None:
            if run.status in active:
                owner = db.execute('SELECT run_id FROM agent_run_claims WHERE task_id=?', (run.task_id,)).fetchone()
                if owner and owner[0] != run.run_id:
                    raise RuntimeError('Task already has an active agent run')
                db.execute('INSERT OR IGNORE INTO agent_run_claims VALUES(?,?)', (run.task_id, run.run_id))
            else:
                db.execute('DELETE FROM agent_run_claims WHERE task_id=? AND run_id=?', (run.task_id, run.run_id))
            db.execute('INSERT INTO agent_runs VALUES(?,?,?) ON CONFLICT(run_id) DO UPDATE SET state=excluded.state',
                       (run.run_id, run.task_id, json.dumps(asdict(run))))
        self._runs[run.run_id] = deepcopy(run)

    def save(self, run):
        with self.transaction() as db:
            self._save(db, run)

    def bind_token(self, run_id, identity):
        with self.transaction() as db:
            run = self._load(db, run_id)
            if run.cancel_requested or run.status not in (RunStatus.QUEUED, RunStatus.RUNNING):
                if db is not None:
                    db.execute('DELETE FROM tokens WHERE identity=?', (identity,))
                return False
            run.token_identity = identity
            self._save(db, run)
            return True

    def request_cancel(self, run_id):
        with self.transaction() as db:
            run = self._load(db, run_id)
            if run is None:
                raise KeyError(run_id)
            if run.status in (RunStatus.QUEUED, RunStatus.RUNNING):
                run.cancel_requested = True
                if db is not None and run.token_identity:
                    db.execute('DELETE FROM tokens WHERE identity=?', (run.token_identity,))
                self._save(db, run)
            return run

    def recover_interrupted(self, run_id):
        """Retire interrupted credentials and release the claim atomically."""
        with self.transaction() as db:
            run = self._load(db, run_id)
            if run is None:
                raise KeyError(run_id)
            if run.status not in (RunStatus.QUEUED, RunStatus.RUNNING):
                return run
            if db is not None:
                if run.token_identity:
                    db.execute('DELETE FROM tokens WHERE identity=?', (run.token_identity,))
                else:
                    # Older SDK hosts did not persist a run-to-token binding.
                    db.execute('DELETE FROM tokens WHERE task_id=?', (run.task_id,))
            run.status = RunStatus.WAITING_BUDGET
            run.error = 'Runtime interrupted; reconcile usage, reservations and the original session before resuming.'
            self._save(db, run)
            return run

    def finish_worker(self, run_id):
        with self.transaction() as db:
            run = self._load(db, run_id)
            if run.cancel_requested and run.status in (RunStatus.QUEUED, RunStatus.RUNNING):
                run.status, run.answer, run.error = RunStatus.CANCELLED, None, None
                self._save(db, run)
            if db is not None and run.token_identity:
                db.execute('DELETE FROM tokens WHERE identity=?', (run.token_identity,))

    def start(self, task_id: str, session_id: str, owner: str | None = None) -> AgentRun:
        run = AgentRun(
            run_id=uuid.uuid4().hex,
            task_id=task_id,
            session_id=session_id,
            status=RunStatus.RUNNING,
            owner=owner,
        )
        self.save(run)
        return run

    def complete(self, run_id: str, answer: str, revision: int | None, *, with_limitations: bool = False) -> None:
        """只有拿到真实结构化工具结果才允许 completed。"""
        if not answer:
            raise ValueError("empty answer cannot be completed")
        run = self.get(run_id)
        run.answer = answer
        run.revision = revision
        run.status = RunStatus.COMPLETED_WITH_LIMITATIONS if with_limitations else RunStatus.COMPLETED
        self.save(run)

    def fail(self, run_id: str, error: str) -> None:
        run = self.get(run_id)
        run.error = error
        run.status = RunStatus.FAILED
        self.save(run)

    def cancel(self, run_id: str) -> None:
        run = self.get(run_id)
        run.status = RunStatus.CANCELLED
        self.save(run)

    def get(self, run_id: str) -> AgentRun:
        with self.transaction() as db:
            run = self._load(db, run_id)
            if run is None:
                raise KeyError(run_id)
            return run

    def list_for_task(self, task_id: str) -> list[AgentRun]:
        if self.repository is not None:
            with self.repository.transaction() as db:
                ids = [
                    row[0]
                    for row in db.execute(
                        "SELECT run_id FROM agent_runs WHERE task_id=? ORDER BY rowid",
                        (task_id,),
                    )
                ]
            return [self.get(run_id) for run_id in ids]
        return [r for r in self._runs.values() if r.task_id == task_id]

    def create_queued(self, task_id: str, session_id: str, owner: str | None = None, mode: str = "full_evaluation") -> AgentRun:
        """先落 queued，再由后台线程推进；防止阻塞 HTTP 事件循环。"""
        import uuid

        run = AgentRun(
            run_id=uuid.uuid4().hex,
            task_id=task_id,
            session_id=session_id,
            status=RunStatus.QUEUED,
            owner=owner,
            mode=mode,
        )
        self.save(run)
        return run

    def mark_running(self, run_id: str) -> bool:
        with self.transaction() as db:
            run = self._load(db, run_id)
            if run.cancel_requested or run.status not in (RunStatus.QUEUED, RunStatus.RUNNING):
                return False
            run.status = RunStatus.RUNNING
            self._save(db, run)
            return True
