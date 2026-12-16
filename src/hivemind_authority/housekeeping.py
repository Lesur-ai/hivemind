"""Core-local schedule for durable authority snapshots and audit export."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging
import math
import time
from uuid import uuid4


async def prune_command_receipts(store, now):
    """Delete only receipts past their seven-day retry window in one audited transaction."""
    from .protocol import Audit
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('housekeeping_clock')
    at = now.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    cutoff = (now.astimezone(timezone.utc) - timedelta(days=7)).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    def read(q):
        rows = list(q.scan('command_receipts'))
        for tenant in q.scan('tenants'):
            rows.extend(q.scoped(tenant['tenant_id']).scan('command_receipts'))
        return q.store_version, [(row['tenant_id'], row['parent_request_id']) for row in rows if row['created_at'] < cutoff]
    version, expired = store.read(None, read)
    if not expired:
        return 0
    deployment = store.deployment_id
    audit = Audit(str(uuid4()), at, 'system', deployment, 'system', deployment,
                  'receipts.prune', 'deployment', deployment, 'success')
    def delete(tx):
        for tenant, key in expired:
            (tx if tenant is None else tx.scoped(tenant)).delete('command_receipts', (key,))
    store.transact(None, version, audit, delete)
    return len(expired)


def job_credentials(q):
    """Credentials named by a queued or running job: the authorization each request was made under.

    A durable job outlives the access credential that requested it (#2925), so
    the expired Claude row it names is kept until the job ends. A payload that
    cannot be read names nothing: that job cannot be restored either.
    """
    import json
    named = set()
    for tenant in q.scan('tenants'):
        scoped = q.scoped(tenant['tenant_id'])
        for space in scoped.scan('spaces'):
            for job in scoped.active_jobs_for_space(space['space_id']):
                try:
                    subject = json.loads(job['payload'])['work']['identity']['subject']
                    if subject['kind'] == 'agent' and type(subject['credential_id']) is str:
                        named.add(subject['credential_id'])
                except (ValueError, TypeError, KeyError):
                    continue
    return frozenset(named)


def prune_claude_credentials(store, at):
    """Drain expired Claude rows in bounded transactions at a fixed cutoff.

    Access rows are read in (expires_at, credential_id) pages; the cursor moves
    past rows a live job keeps, so they never hide newer expired rows (#2925).
    """
    from .protocol import Audit
    cursor = [('', '')]

    def candidates(q):
        replays, page = q.expired_claude_rows(at, after=cursor[0])
        named = job_credentials(q)
        return q.store_version, (replays, page, tuple((tenant, credential) for tenant, credential, _ in page
                                                      if credential not in named))

    def prune(tx, replays, accesses):
        # Read again in the deleting transaction: a job admitted since keeps its row.
        named = job_credentials(tx)
        for digest in replays:
            tx.delete('claude_replays', (digest,))
        for tenant, credential_id in accesses:
            if credential_id in named:
                continue
            q = tx.scoped(tenant)
            q.delete('claude_access', (credential_id,))
            q.delete('credentials', (credential_id,))

    deployment = store.deployment_id
    while True:
        version, (replays, page, accesses) = store.read(None, candidates)
        if not replays and not page:
            return
        if replays or accesses:
            audit = Audit(str(uuid4()), at, 'system', deployment, 'system', deployment,
                          'claude_oauth_prune', 'deployment', deployment, 'success')
            store.transact(None, version, audit, lambda tx: prune(tx, replays, accesses))
        if page:
            following = (page[-1][2], page[-1][1])
            if following <= cursor[0]:
                return  # A page that does not move the cursor would be read forever.
            cursor[0] = following


def current_oauth_credentials(q, at):
    """Access credentials of the refresh grants still in use: not consumed, not revoked, not expired at ``at``.

    Revocation by access token and a durable job's admission resolve an OAuth
    credential through the refresh grant that names it, so the one a live
    connection would present next is kept even after it has expired (#3290).
    """
    return frozenset(
        grant['resulting_credential_id']
        for tenant in q.scan('tenants') for grant in q.scoped(tenant['tenant_id']).scan('oauth_grants')
        if grant['kind'] == 'refresh' and grant['resulting_credential_id'] is not None
        and grant['consumed_at'] is None and grant['revoked_at'] is None and at < grant['expires_at'])


def prune_oauth_credentials(store, at):
    """Drain expired generic OAuth access credentials in bounded transactions at a fixed cutoff (#3290).

    Every token refresh leaves the previous access credential behind. A row is
    deleted only when it is an OAuth credential past ``not_after`` that no
    queued or running job names (#2925) and that no refresh grant still in use
    points to. The refresh grants stay for replay detection: only their
    pointer to a deleted credential is cleared, in the same transaction. The
    cursor moves past kept rows, as for Claude rows.
    """
    from .protocol import Audit
    cursor = [('', '')]

    def kept(q):
        return job_credentials(q) | current_oauth_credentials(q, at)

    def candidates(q):
        page = q.expired_oauth_credentials(at, after=cursor[0])
        keep = kept(q)
        return q.store_version, (page, tuple((tenant, credential) for tenant, credential, _ in page
                                             if credential not in keep))

    def prune(tx, selected):
        # Read again in the deleting transaction: a job admitted or a grant issued since keeps its row.
        keep = kept(tx)
        selected = [(tenant, credential) for tenant, credential in selected if credential not in keep]
        for tenant in sorted({tenant for tenant, _ in selected}):
            q = tx.scoped(tenant)
            # Positive evidence only, on each row as it is now.
            doomed = set()
            for credential_id in (credential for owner, credential in selected if owner == tenant):
                row = q.get('credentials', (credential_id,))
                if (row is not None and row['kind'] == 'oauth' and row['not_after'] is not None
                        and row['not_after'] <= at and q.get('claude_access', (credential_id,)) is None):
                    doomed.add(credential_id)
            for grant in q.scan('oauth_grants'):
                if grant['resulting_credential_id'] in doomed:
                    q.put('oauth_grants', dict(grant) | {'resulting_credential_id': None})
            for credential_id in sorted(doomed):
                q.delete('credentials', (credential_id,))

    deployment = store.deployment_id
    while True:
        version, (page, selected) = store.read(None, candidates)
        if not page:
            return
        if selected:
            audit = Audit(str(uuid4()), at, 'system', deployment, 'system', deployment,
                          'oauth_credential_prune', 'deployment', deployment, 'success')
            store.transact(None, version, audit, lambda tx: prune(tx, selected))
        following = (page[-1][2], page[-1][1])
        if following <= cursor[0]:
            return  # A page that does not move the cursor would be read forever.
        cursor[0] = following


async def _retry_conflict(attempt, retries=3):
    from .protocol import StoreError
    for remaining in range(retries, -1, -1):
        try:
            return await attempt()
        except StoreError as error:
            if str(error) != 'conflict' or not remaining:
                raise


async def _settle(tasks, stop=None):
    try:
        return await asyncio.shield(tasks)
    except asyncio.CancelledError:
        if stop is not None:
            stop.set()
        while not tasks.done():
            try:
                await asyncio.shield(tasks)
            except asyncio.CancelledError:
                pass
        tasks.result()
        raise


# #3433: jobs that take the store's export lock share one in-process lock, so
# Core never collides with itself on it (the prune used to fail at every start
# while the export held it) and their audit passes never overlap.
AUDIT_JOBS = frozenset({'export', 'prune', 'verify'})


class Housekeeping:
    def __init__(self, snapshot, export, *, clock=time.monotonic,
                 snapshot_interval=86400, export_interval=3600, retry_interval=60,
                 prune=None, prune_interval=86400, reconcile=None, mesh_reconcile=None, operational=None,
                 verify=None, verify_interval=900):
        if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0
               for value in (snapshot_interval, export_interval, retry_interval, prune_interval, verify_interval)):
            raise ValueError('housekeeping_interval')
        self._jobs = (('snapshot', snapshot, snapshot_interval), ('export', export, export_interval))
        if prune is not None:
            self._jobs += (('prune', prune, prune_interval),)
        if verify is not None:
            # #3433: the daily full verification; its action decides whether one is due.
            self._jobs += (('verify', verify, verify_interval),)
        if reconcile is not None:
            self._jobs += (('reconcile', reconcile, 86400),)
        if mesh_reconcile is not None:
            self._jobs += (('mesh', mesh_reconcile, 86400),)
        if operational is not None:
            # OP7 (#1493): its own job so a failure never re-runs the authority snapshot.
            self._jobs += (('operational', operational, snapshot_interval),)
        self._clock, self._retry = clock, retry_interval
        self._due = {name: float('-inf') for name, _, _ in self._jobs}
        self._lock = asyncio.Lock()
        self._audit_lock = asyncio.Lock()
        self._job_locks = {name: asyncio.Lock() for name, _, _ in self._jobs}
        self._retries = {'verify': verify_interval}

    async def tick(self):
        """Run each due task once; failures retry independently without secret logs."""
        async with self._lock:
            await _settle(asyncio.gather(*(self._invoke(*job) for job in self._jobs)))

    async def _invoke(self, name, action, interval):
        async with self._job_locks[name]:
            if self._clock() < self._due[name]:
                return
            try:
                if name in AUDIT_JOBS:
                    async with self._audit_lock:
                        result = await action()
                        if name == 'prune' and result is True:
                            interval = self._retry  # Yield to export and verification between batches.
                else:
                    await action()
            except Exception as error:
                from .protocol import StoreError
                from .snapshot_remote import SnapshotError
                from live_mem.core.exact_io import ExactStorageIOError
                allowed = {'audit', 'conflict', 'input', 'snapshot', 'snapshot_disk_full', 'audit_tip_ahead',
                           'snapshot_format', 'snapshot_input', 'snapshot_integrity',
                           'snapshot_manifest', 'snapshot_verification',
                           'verification_failed', 'verification_timeout'}
                from hivemind_storage.sqlite import StoreError as LocalStoreError
                code = str(error) if isinstance(error, (StoreError, SnapshotError, ExactStorageIOError)) and str(error) in allowed else 'unexpected_error'
                if isinstance(error, LocalStoreError) and str(error).startswith(('operational_', 'store_')):
                    code = str(error)
                # The type alone says which failure an unexpected code hides; its message may hold secrets.
                kind = f' type={type(error).__name__}' if code == 'unexpected_error' else ''
                logging.getLogger(__name__).warning('authority %s failed code=%s%s; retry scheduled', name, code, kind)
                self._due[name] = self._clock() + self._retries.get(name, self._retry)
            else:
                self._due[name] = self._clock() + interval

    async def run(self, stop: asyncio.Event):
        """Run inside Core until stopped; no additional service is required."""
        async def worker(name, action, interval):
            while not stop.is_set():
                await self._invoke(name, action, interval)
                delay = max(0.0, self._due[name] - self._clock())
                try:
                    await asyncio.wait_for(stop.wait(), timeout=delay)
                except TimeoutError:
                    pass
        tasks = asyncio.gather(*(worker(*job) for job in self._jobs))
        await _settle(tasks, stop)


class AuthorityJobs:
    """Own Core's snapshot, audit export and retention jobs through shutdown."""
    def __init__(self, store, storage, *, exporter=None, snapshot=None, clock=time.monotonic,
                 wall=lambda: datetime.now(timezone.utc), retention_days=90, audit_prefix='_system/audit/', mesh_reconcile=None,
                 operational=None, full_verification=None):
        if type(retention_days) is not int or retention_days < 1:
            raise ValueError('housekeeping_retention')
        if exporter is None:
            from .export import AuditExporter, StorageAuditSink
            exporter = AuditExporter(store, StorageAuditSink(storage, prefix=audit_prefix))
        if snapshot is None:
            from .snapshot_remote import publish
            snapshot = publish
        self.store, self.storage, self.exporter, self.snapshot = store, storage, exporter, snapshot
        self.wall, self.retention_days = wall, retention_days
        self._mesh_reconcile = mesh_reconcile
        self._operational = operational
        self._full_verification = full_verification
        self.reconciler = None
        self.schedule = Housekeeping(self._snapshot, self._export, prune=self._prune,
                                     reconcile=self._reconcile, mesh_reconcile=mesh_reconcile, clock=clock,
                                     operational=None if operational is None else self._operational_snapshot,
                                     verify=None if full_verification is None else self._verify)
        self._stop, self._task, self._stop_task, self._close_task = asyncio.Event(), None, None, None

    def _now(self):
        value = self.wall()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError('housekeeping_clock')
        return value.astimezone(timezone.utc)

    async def _snapshot(self):
        now = self._now().isoformat(timespec='microseconds').replace('+00:00', 'Z')
        await self.snapshot(self.store, self.storage, now=now)

    async def _operational_snapshot(self):
        await self._operational(now=self._now())

    async def _export(self):
        await self.exporter.export(now=self._now())

    async def _verify(self):
        """Run the full verification in a separate process once the checkpoint is 20 hours old (#3433).

        A missing or unusable checkpoint part is due at once. Past 23 hours no
        pass uses it, so a run that keeps failing degrades to full in-process
        verification, never to a checkpoint that stands longer. A run that
        finds damage (``audit``) removes the checkpoint at once.
        """
        from .checkpoint import REFRESH_AGE, age
        current = await asyncio.to_thread(age, self.store)
        if current is not None and current < REFRESH_AGE:
            return
        # Shutdown must not wait for a long child: stopping cancels it, and
        # run_full_verification kills the process before returning.
        child = asyncio.create_task(self._full_verification())
        stopped = asyncio.create_task(self._stop.wait())
        try:
            await asyncio.wait({child, stopped}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopped.cancel()
            if not child.done():
                child.cancel()
                try:
                    await child
                except asyncio.CancelledError:
                    pass
        if child.cancelled():
            return
        try:
            child.result()
        except Exception as error:
            from .checkpoint import discard
            from .protocol import StoreError
            if isinstance(error, StoreError) and str(error) == 'audit':
                # Evidence of damage: no pass may start from the checkpoint any
                # more, so the next start, export or prune fails closed.
                await asyncio.to_thread(discard, self.store)
            raise

    async def _prune(self):
        from .protocol import Audit
        now = self._now()
        at = now.isoformat(timespec='microseconds').replace('+00:00', 'Z')
        deployment = self.store.deployment_id
        audit = Audit(str(uuid4()), at, 'system', deployment, 'system', deployment,
                      'audit.prune', 'deployment', deployment, 'success')
        batch = await self.exporter.prune(audit, now=now, retention_days=self.retention_days)
        # #3433: these short transactions read a version and commit at once; a
        # concurrent authority write between the two is retried here, cheaply,
        # instead of failing the whole job and repeating the audit prune.
        await _retry_conflict(lambda: prune_command_receipts(self.store, now))
        if getattr(self.store, 'dialect', None) in ('sqlite', 'postgres'):
            await _retry_conflict(lambda: _settle(asyncio.create_task(
                asyncio.to_thread(prune_claude_credentials, self.store, at))))
            await _retry_conflict(lambda: _settle(asyncio.create_task(
                asyncio.to_thread(prune_oauth_credentials, self.store, at))))

        return getattr(batch, 'more', False)

    async def reconcile(self):
        if self._mesh_reconcile is not None:
            await self.schedule._invoke('mesh', self._mesh_reconcile, 86400)

    async def _reconcile(self):
        if self.reconciler is None:
            return
        spaces = self.reconciler
        failed = False
        for tenant, space in spaces.pending_reconciliations():
            try:
                await spaces.reconcile(tenant, space, self.store.deployment_id)
            except Exception:
                failed = True
                logging.getLogger(__name__).warning('authority space reconciliation failed')
        if failed:
            raise RuntimeError('space_reconciliation_failed')

    def start(self):
        if self._task is not None or self._stop_task is not None or self._close_task is not None:
            raise ValueError('housekeeping_state')
        self._task = asyncio.create_task(self.schedule.run(self._stop))

    async def stop(self):
        if self._stop_task is None:
            self._stop.set()
            async def finish_stop():
                if self._task is not None:
                    await self._task
            self._stop_task = asyncio.create_task(finish_stop())
        return await _settle(self._stop_task)

    async def close(self):
        if self._close_task is None:
            async def finish():
                try:
                    await self.stop()
                finally:
                    await self.exporter.export(now=self._now(), shutdown=True)
            self._close_task = asyncio.create_task(finish())
        return await _settle(self._close_task)
