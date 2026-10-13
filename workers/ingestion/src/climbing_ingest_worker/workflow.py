"""Small client for the shared PostgreSQL workflow contract.

No eligibility or retry SQL belongs here. Keep the owner connection alive for
the allocation; publish domain outputs and the workflow receipt on the caller's
transaction. A heartbeat never creates a progress receipt.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import re
from typing import Any, Iterator
from uuid import uuid4

from psycopg.types.json import Jsonb


def transition(conn: Any, action: str, **args: Any) -> Any:
    row=conn.execute('SELECT rockingest_workflow(%s,%s) AS result', [action, Jsonb(args)]).fetchone()
    return row['result'] if isinstance(row,dict) else row[0]


_active_claim: ContextVar[Any] = ContextVar('rockingest_workflow_claim',default=None)
_transaction: ContextVar[Any] = ContextVar('rockingest_workflow_transaction',default=None)


@contextmanager
def connection(database_url: str, **kwargs: Any):
    """Fence each transaction; borrow the output transaction when one is bound.

    This is explicit at the database adapters, without patching the driver or
    holding a database transaction open during provider/network work.
    """
    import psycopg
    active=_transaction.get()
    if active is not None:
        url,conn=active
        if url!=database_url:
            raise RuntimeError('Workflow output transaction cannot cross databases')
        prior=conn.row_factory
        conn.row_factory=kwargs.get('row_factory',psycopg.rows.tuple_row)
        try:
            yield conn
        finally:
            conn.row_factory=prior
    else:
        with psycopg.connect(database_url,**kwargs) as conn:
            owned=_active_claim.get()
            if owned is not None:
                owned.heartbeat(conn)
            yield conn


@contextmanager
def output_transaction(database_url: str, owned: Any):
    """Publish all domain outputs, receipts and successors in one commit."""
    if owned is None:
        raise RuntimeError('Native output requires a durable workflow claim')
    if _transaction.get() is not None:
        with connection(database_url) as conn:
            owned.require(conn)
            yield conn
        return
    with connection(database_url) as conn:
        owned.require(conn)
        token=_transaction.set((database_url,conn))
        try:
            yield conn
        finally:
            _transaction.reset(token)


def bind_claim(owned: Any):
    if _active_claim.get() is not None:
        raise RuntimeError('Another workflow claim is already bound')
    return _active_claim.set(owned)


def unbind_claim(token: Any):
    _active_claim.reset(token)


class Database:
    def __init__(self,database_url: str):
        self.database_url=database_url

    def connect(self):
        from psycopg.rows import dict_row
        return connection(self.database_url,row_factory=dict_row)


def peek(db: Any, executor: str, service_class: str, *, kind: str | None = None,
         source_document_id: str | None = None) -> dict | None:
    with db.connect() as conn:
        if not conn.execute('SELECT rockingest_automation_allowed() AS allowed').fetchone()['allowed']:
            return None
        # Also called by the lightweight coordinator. Doing bounded recovery at
        # allocation entry lets an executor start after coordinator restart.
        transition(conn, 'reconcile')
        return transition(conn, 'peek', executor=executor, serviceClass=service_class, kind=kind,sourceDocumentId=source_document_id)


class Claim:
    def __init__(self, task: dict, lease_seconds: int):
        self.task = task
        self._token = task['claim_token']
        self.lease_seconds = lease_seconds
        self.initial_progress_units = task['progress_units']

    @property
    def token(self) -> str:
        return self._token

    @property
    def id(self) -> str:
        return self.task['id']

    def act(self, conn: Any, action: str, **args: Any) -> dict:
        result = transition(conn, action, taskId=self.id, token=self.token, **args)
        self.task = result
        return result

    @property
    def progressed(self) -> bool:
        return self.task['progress_units'] > self.initial_progress_units

    def require(self, conn: Any) -> None:
        self.act(conn, 'assert')

    def heartbeat(self, conn: Any) -> None:
        self.act(conn, 'heartbeat', leaseSeconds=self.lease_seconds)

    def checkpoint(self, conn: Any, key: str, evidence: dict) -> None:
        digest = sha256(json.dumps(evidence, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.act(conn, 'checkpoint', key=key, sha256=digest, evidence=evidence)

    def finish(self, conn: Any, evidence: dict, *, successors: list[dict] | None = None) -> None:
        digest = sha256(json.dumps(evidence, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.act(conn, 'finish', sha256=digest, evidence=evidence, successors=successors or [])

    def defer(self, conn: Any, reason: str, *, state: str = 'ready', classification: str = 'working',
              retry_seconds: int | None = None) -> None:
        retry_at = (datetime.now(timezone.utc) + timedelta(seconds=retry_seconds)).isoformat() if retry_seconds is not None else None
        self.act(conn, 'defer', state=state, reason=reason, interruptionClass=classification, retryAt=retry_at)


@contextmanager
def claim(db: Any, executor: str, service_class: str, *, task_id: str | None = None,
          kind: str | None = None, lease_seconds: int = 300) -> Iterator[Claim | None]:
    token = str(uuid4())
    with db.connect() as owner:
        request_id = os.environ.get('TOPOMARE_WORK_REQUEST_ID')
        if request_id:
            if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{7,127}', request_id):
                raise ValueError('Invalid native work request identity')
            owner.execute("SELECT set_config('rockingest.host_request_id',%s,true)", [request_id])
        owner.execute("SELECT pg_advisory_lock(hashtext('rockingest-workflow-claim'),hashtext(%s))", [token])
        try:
            if owner.execute('SELECT rockingest_automation_allowed() AS allowed').fetchone()['allowed']:
                task = transition(owner, 'claim', executor=executor, serviceClass=service_class,
                    taskId=task_id, kind=kind, token=token, leaseSeconds=lease_seconds)
            else:
                task = None
            owner.commit()
            yield Claim(task, lease_seconds) if task else None
        finally:
            # Roll back any interrupted claim transaction before unlocking; the
            # context's connection close also releases the lock on hard exits.
            if not owner.closed:
                owner.rollback()
                owner.execute("SELECT pg_advisory_unlock(hashtext('rockingest-workflow-claim'),hashtext(%s))", [token])
