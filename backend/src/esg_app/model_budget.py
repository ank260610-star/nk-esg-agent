"""Shared CNY admission ledger. Integer micro-CNY; unresolved requests retain reservations."""
import sqlite3
import uuid
from pathlib import Path


class BudgetBlocked(RuntimeError):
    def __init__(self, message, *, reason="unknown", required_micro=None, available_micro=None):
        super().__init__(message)
        self.reason = reason
        self.required_micro = required_micro
        self.available_micro = available_micro

    def public_message(self):
        if self.reason == "insufficient" and self.required_micro is not None and self.available_micro is not None:
            return (f"剩余额度{self.available_micro / 1_000_000:.6f}元，"
                    f"本次请求最多需预留{self.required_micro / 1_000_000:.6f}元；"
                    "为遵守累计上限已暂停，该请求尚未发送。已保存结果保留，请勿重新启动整份分析。")
        if self.reason == "reconciliation":
            return "存在尚未核清的请求费用，已暂停；请先核对账本。已保存结果和原会话保留，不自动重跑或释放预留。"
        return "费用或模型请求校验未通过，已暂停；请核对额度及请求用量。已保存结果和原会话保留。"



class ModelBudget:
    def __init__(self, path, *, cap_micro=0, checkpoint_micro=5_000_000):
        if type(cap_micro) is not int or not 0 <= cap_micro <= 10_000_000:
            raise ValueError('Cap must be an integer from zero to 10 CNY')
        if type(checkpoint_micro) is not int or not 0 < checkpoint_micro <= 10_000_000:
            raise ValueError('Invalid checkpoint')
        self.path = str(Path(path).resolve())
        self.cap = cap_micro
        self.checkpoint = checkpoint_micro
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS budget_hold (reason TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS budget_requests (request_id TEXT PRIMARY KEY, model_role TEXT, reserve_micro INTEGER, charge_micro INTEGER, settled INTEGER)')

    def reserve(self, role, upper_bound_micro):
        if role not in ('sdk', 'extractor') or type(upper_bound_micro) is not int or upper_bound_micro <= 0:
            raise ValueError('Positive integer bound and known model role required')
        with sqlite3.connect(self.path, timeout=10) as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM budget_hold LIMIT 1').fetchone():
                raise BudgetBlocked('Budget is paused for reconciliation', reason='reconciliation')
            committed = db.execute('SELECT COALESCE(SUM(CASE WHEN settled=1 THEN charge_micro ELSE reserve_micro END),0) FROM budget_requests').fetchone()[0]
            limit = min(self.cap, self.checkpoint)
            if committed + upper_bound_micro > limit:
                raise BudgetBlocked('Combined budget checkpoint/cap would be exceeded; request not admitted',
                                    reason='insufficient', required_micro=upper_bound_micro,
                                    available_micro=max(0, limit - committed))
            rid = uuid.uuid4().hex
            db.execute('INSERT INTO budget_requests VALUES(?,?,?,NULL,0)', (rid, role, upper_bound_micro))
        return rid

    def settle(self, request_id, actual_micro):
        if type(actual_micro) is not int or actual_micro < 0:
            raise ValueError('Non-negative integer charge required')
        overrun = False
        with sqlite3.connect(self.path, timeout=10) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT reserve_micro,charge_micro,settled FROM budget_requests WHERE request_id=?', (request_id,)).fetchone()
            if row is None:
                raise ValueError('Unknown request')
            if row[2]:
                if row[1] != actual_micro:
                    raise ValueError('Conflicting settlement')
                return
            if actual_micro > row[0]:
                db.execute('INSERT INTO budget_hold VALUES (?)', ('usage exceeds reserved bound',))
                overrun = True
            db.execute('UPDATE budget_requests SET charge_micro=?,settled=1 WHERE request_id=?', (actual_micro, request_id))
        if overrun:
            raise BudgetBlocked('Charge exceeds reserved bound; ledger paused')

    def pause(self):
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO budget_hold VALUES (?)', ('provider usage requires reconciliation',))

    def snapshot(self):
        with sqlite3.connect(self.path) as db:
            charged, reserved = db.execute('SELECT COALESCE(SUM(CASE WHEN settled=1 THEN charge_micro ELSE 0 END),0), COALESCE(SUM(CASE WHEN settled=0 THEN reserve_micro ELSE 0 END),0) FROM budget_requests').fetchone()
        return dict(charged_micro=charged, reserved_micro=reserved, cap_micro=self.cap,
                    checkpoint_micro=self.checkpoint, admission_limit_micro=min(self.cap,self.checkpoint))
