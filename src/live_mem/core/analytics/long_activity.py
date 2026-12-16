"""Bounded STATS-3 background observation of LONG and archive receipts.

No independent business queue, source text, provider error, secret or path is
persisted. A shared Graph job retains one operation per submitting space;
(destination, op) is the cross-space creation deduplication key.
"""
from __future__ import annotations

import asyncio
import re
import uuid
from datetime import timedelta

from . import records as rec
from .activity import count, destination, time_value
from .store import load_day

MAX_TRACKED = 10000
MAX_SPACES = 100  # spaces handled by one snapshot pass; the next cycle continues (#3752)
MAX_SAMPLES = 10000
PAGE_SIZE = 100
HISTORY_PAGES = 5  # Graph's process history is capped at 500 jobs.
OBSERVER_SECONDS = 60
SNAPSHOT_SECONDS = 3600
NETWORK_SECONDS = 60
CYCLE_SECONDS = 60
MAX_PENDING = 2999  # + one overflow probe fits three 1000-object pages.
MAX_STATUS_LOOKUPS = 100


class LongActivity:
    def __init__(self, writer, bridge=None):
        self.writer = writer
        self.bridge = bridge
        self.rows = {}  # current-generation revisions; bounded, terminal entries evicted first
        self.bindings = {}
        self.failed_here = {}
        self.archive_jobs = {}
        self.archive_counts = {}
        self.last_poll = None
        self.last_snapshot = None
        self.samples = {}
        # Proof invalidation must survive eviction from the dedup cache.
        # Reconciled to each bounded verified collection set below.
        self.inventory_spaces = set()
        self._inventory_seeded = False
        self._inventory_failed_at = None
        self.restored = False
        self.need_status = set()
        self.status_cursor = 0
        self._targets = {}
        self._source_failures = set()
        # Last space of the previous snapshot pass; None when the rotation is complete (memory only:
        # a restart starts a rotation of ceil(spaces / MAX_SPACES) cycles).
        self._rotation_after = None
        # A rotation is unfinished from its first batch until a pass observes the last space: the cursor
        # alone cannot say so (it is None before the first batch completes, after an interrupted first
        # batch, and after a skipped single space) (#3845).
        self._rotation_open = False
        self._pass_open = False
        self._pass_start = None
        self._pass_first = None
        self._skipped_spaces = set()
        self._pass_spaces = ()
        self._pass_size = 0
        self._batch_size = None  # None = MAX_SPACES; halves after an interrupted pass, regrows after a full one

    def _key(self, row):
        return (row['space'], row['family'], row['op'])

    def _store(self, row, *, binding=None):
        key = self._key(row)
        if key not in self.rows and len(self.rows) >= MAX_TRACKED:
            terminal = next((k for k, r in self.rows.items() if r['state'] in rec.TERMINAL_STATES), None)
            if terminal is None:
                self.writer._drop(row['space'], self.writer._now())
                return False
            self.rows.pop(terminal)
            self.bindings.pop(terminal, None)
            self.failed_here.pop(terminal, None)
            self.archive_jobs.pop(terminal, None)
            self.archive_counts.pop(terminal, None)
        self.rows[key] = row
        self.bindings[key] = binding or self.writer.registry.binding(row['space'])
        return True

    def _emit(self, row):
        self.writer.emit(rec.operation, binding=self.bindings[self._key(row)], **row)

    def _revise(self, row, **changes):
        if all(row.get(k) == v for k,v in changes.items()):
            return row
        updated = {**row, **changes, 'rev': row['rev'] + 1}
        if updated['state'] in rec.TERMINAL_STATES and updated.get('finished_at') is None:
            updated['finished_at'] = rec.iso(self.writer._now())
        if self._store(updated, binding=self.bindings.get(self._key(row))):
            self._emit(updated)
        return updated

    def _current(self, row):
        key = self._key(row)
        bound = self.bindings[key]
        current = self.writer.registry.binding(row['space'])
        return current[0] == bound[0] and (bound[1] is None or bound[1] == current[1])

    def submitted(self, space, config, documents, result, *, queued_at, binding=None, requested_by=None):
        target = destination(config.url, config.memory_id)
        # #3098: the tool layer's caller, captured from the request; never read
        # here, since this writer also runs from background observation. A value
        # the record cannot hold leaves the field empty rather than drop the row.
        try:
            requested_by = rec._label(requested_by)
        except rec.RecordError:
            requested_by = None
        items = result.get('items') if type(result) is dict else None
        if type(items) is not list:
            if type(result) is dict and result.get('status') in ('error', 'queue_full'):
                items = [dict(status='failed')]
            else:
                self.writer._drop(space, self.writer._now())
                return
        by_path = {d.get('source_path'): d for d in documents if type(d) is dict}
        for item in items:
            if type(item) is not dict:
                self.writer._drop(space, self.writer._now())
                continue
            job = item.get('job_id')
            state = item.get('status')
            if job is not None and (type(job) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,90}',job)):
                self.writer._drop(space,self.writer._now())
                continue
            refusal = not job and state in ('error', 'queue_full', 'failed')
            if refusal:
                state = 'failed'
            if state == 'changed_skipped':
                state = 'skipped'
            if state not in ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'skipped'):
                self.writer._drop(space, self.writer._now())
                continue
            op = job if type(job) is str else 'submission_' + uuid.uuid4().hex
            # Destination namespaces can have the same Graph job identifier.
            op = target + ':' + op
            key = (space, 'long_document', op)
            previous = self.rows.get(key)
            if previous is not None and self._current(previous):
                continue  # coalesced resubmission: no new volume/operation
            doc = by_path.get(item.get('source_path'))
            volume_docs = [doc] if doc is not None else (documents if refusal else [])
            size = None
            if volume_docs and (not refusal or item.get('status')=='queue_full'):
                # Graph admission already validated the encoding. Exact decoded
                # length needs only length/padding, never another 50 MiB decode
                # or a synchronous content scan on the request event loop.
                try:
                    sizes = []
                    for document in volume_docs:
                        encoded = document['content_base64']
                        if type(encoded) is not str or len(encoded)%4:
                            raise ValueError('unverified_encoding')
                        sizes.append(len(encoded)//4*3 - (2 if encoded.endswith('==') else int(encoded.endswith('='))))
                    size = sum(sizes)
                except (KeyError, ValueError, TypeError):
                    pass
            row = dict(space=space, family='long_document', op=op, rev=0,
                       state=state, origin='manual', requested_by=requested_by, destination=target,
                       queued_at=time_value(item.get('created_at')) or time_value(queued_at),
                       started_at=time_value(item.get('started_at')),
                       finished_at=time_value(item.get('finished_at')),
                       error='submission_refused' if refusal else None,
                       measures=dict(documents_submitted=len(volume_docs) if volume_docs else None,
                                     bytes_submitted=size,
                                     created_entities=count(item.get('created_entities')) if state in rec.TERMINAL_STATES else None,
                                     created_relations=count(item.get('created_relations')) if state in rec.TERMINAL_STATES else None))
            if state in rec.TERMINAL_STATES and row['finished_at'] is None:
                row['finished_at'] = rec.iso(self.writer._now())
            if self._store(row, binding=binding):
                self._emit(row)

    def archive(self, space, record, *, state=None, failed=False, started=False):
        op = record['preimage_id']
        key = (space, 'long_archive', op)
        if key not in self.rows and len(self.rows)>=MAX_TRACKED and all(r['state'] in rec.ACTIVE_STATES for r in self.rows.values()):
            self.writer._drop(space,self.writer._now())
            return
        previous = self.rows.get(key)
        if previous is not None and not self._current(previous):
            previous = None
        if previous is not None and previous['state'] in rec.TERMINAL_STATES:
            if not (previous['state']=='unknown' and state=='succeeded'):
                return  # A later positive projector receipt may correct derived unknown.
        state = state or ('blocked' if record.get('error') else 'queued')
        jobs = self.archive_jobs.setdefault(key,set())
        if len(jobs) + len(record.get('jobs',{})) <= 500:
            jobs.update(record.get('jobs',{}).values())
        else:
            self.writer._drop(space,self.writer._now())
        if failed:
            self.failed_here[key] = self.failed_here.get(key, 0) + 1
        failures = (previous or {}).get('measures', {}).get('failed_passes', 0)
        # The projector's retry counters may reset after any document ACK or manual retry.
        failures = max(failures + int(failed), record.get('failures', 0))
        row = dict(space=space, family='long_archive', op=op,
                   rev=0 if previous is None else previous['rev'] + 1,
                   state=state, origin='automatic', queued_at=time_value(record['created_at']),
                   started_at=None, finished_at=None, error=record.get('error'),
                   destination=None, attempts=failures + int(state == 'succeeded'),
                   measures=dict(documents=len(record['documents']),
                       bytes=sum(d['size_bytes'] for d in record['documents']), failed_passes=failures,
                       archive_separate=record.get('version',2)==2,
                       created_entities=(previous or {}).get('measures',{}).get('created_entities'),
                       created_relations=(previous or {}).get('measures',{}).get('created_relations')))
        if started:
            row['started_at'] = rec.iso(self.writer._now())
        if previous:
            row['started_at'] = previous.get('started_at') or row['started_at']
            row['destination'] = previous.get('destination')
        if state in rec.TERMINAL_STATES:
            row['finished_at'] = rec.iso(self.writer._now())
        # Ignore repeated observations with the same semantic state.
        if previous is not None and {k:v for k,v in previous.items() if k != 'rev'} == {k:v for k,v in row.items() if k != 'rev'}:
            return
        if self._store(row):
            self._emit(row)

    def close_space(self, space):
        self.inventory_spaces.discard(space)
        for row in list(self.rows.values()):
            if row["space"]==space and row["state"] in rec.ACTIVE_STATES and self._current(row):
                self._revise(row,state="cancelled",reason="space_deleted")

    async def restore(self):
        """Re-track observed active operations, never backfill from Graph history."""
        latest = {}
        now = self.writer._now()
        for age in range(self.writer.retention_days - 1, -1, -1):
            loaded = await load_day(self.writer._storage, self.writer.registry.cache,
                                    (now - timedelta(days=age)).date())
            if loaded.unreadable:
                continue  # The unreadable day already has a source_unreachable coverage gap.
            for record in loaded.records.values():
                if record.get('kind') != 'operation' or record.get('family') not in ('long_document','long_archive'):
                    continue
                key = rec.operation_identity(record)
                previous = latest.get(key)
                if previous is None or rec.revision_key(record) > rec.revision_key(previous):
                    latest[key] = record
                if len(latest) > 100000:
                    self.writer._drop(rec.INSTANCE_SCOPE, now)
                    self.restored = True
                    return  # bounded loss; do not rescan an over-cap history every minute
            await asyncio.sleep(0)
        for record in latest.values():
            key = (record['space'], record['family'], record['op'])
            if record['state'] not in rec.ACTIVE_STATES and key not in self.rows:
                continue
            epoch = self.writer.registry.lifecycle_epoch(record['space'])
            gen = await self.writer.registry.for_write(record['space'])
            if (gen is None or record.get('gen') != gen
                    or self.writer.registry.lifecycle_epoch(record['space']) != epoch):
                continue
            fields = {k:v for k,v in record.items() if k in rec._OPERATION_FIELDS}
            row = dict(space=record['space'], **fields,
                       measures={k:v for k,v in record.items() if k not in rec._COMMON_FIELDS | rec._OPERATION_FIELDS})
            existing = self.rows.get(self._key(row))
            if existing is None:
                self._store(row)
            elif self._current(existing):
                # Hooks may observe a retry/ACK while the background history is
                # loading. Preserve that new state, adding the durable attempt
                # baseline rather than reopening it with an old active row.
                merged = {**row, **existing, 'rev': max(row['rev'],existing['rev']) + 1}
                merged['measures'] = {**row['measures'], **existing['measures']}
                if row['family']=='long_archive':
                    failures = max(row['measures'].get('failed_passes',0) + self.failed_here.get(key,0),
                                   existing['measures'].get('failed_passes',0))
                    merged['measures']['failed_passes'] = failures
                    merged['attempts'] = failures + int(merged['state']=='succeeded')
                if self._store(merged, binding=self.bindings[key]):
                    self._emit(merged)
        self.restored = True

    async def _resolve(self, space, archive=False):
        if self.bridge is None:
            from ..graph_bridge import get_graph_bridge
            self.bridge = get_graph_bridge()
        return await self.bridge.analytics_target(space, archive=archive)

    async def _target(self, space, archive=False):
        key = (space,archive)
        if key not in self._targets:
            self._targets[key] = await self._resolve(space,archive)
        return self._targets[key]

    def _source(self, space, family, available, *, limited=False):
        if not available:
            self._source_failures.add((space,family))
        elif (space,family) in self._source_failures:
            return
        self._sample(('source',space,family), self.writer._now(),
                     {family+'_source_available': available, family+'_source_limited': limited},space=space)

    def _seed_inventory(self):
        # A restart must not strand durable True when the first storage call
        # fails. Reuse loaded state before entering the timeout, without I/O.
        index = self.writer.index
        if self._inventory_seeded or index is None or not index.ready:
            return
        self.inventory_spaces.update(index.positive_inventory_spaces(self.writer._now()))
        self.inventory_spaces.update(r['space'] for r in self.writer.buffered()
            if r.get('kind')=='snapshot' and r.get('archive_inventory_available') is True
            and 'space' in r)
        self._inventory_seeded = True
        if self._inventory_failed_at is not None:
            for space in list(self.inventory_spaces):
                self._inventory_unavailable(space,self._inventory_failed_at)
            self._inventory_failed_at = None

    async def cycle(self):
        self._seed_inventory()
        self._targets = {}
        self._source_failures = set()
        try:
            async with asyncio.timeout(CYCLE_SECONDS):
                await self._cycle()
        except Exception:
            self._seed_inventory()  # index may have warmed during the failed await
            if not self._inventory_seeded:
                self._inventory_failed_at = self._inventory_failed_at or self.writer._now()
            interrupted = self._pass_open
            if interrupted:
                # A snapshot pass was interrupted: its queued Graph observations are lost, so the
                # whole batch is redone at the next cycle (observations are idempotent).
                if self._pass_size > 1:
                    # Too many spaces for one deadline: retry the batch smaller, so the rotation always advances.
                    self._batch_size = self._pass_size//2
                    self._rotation_after = self._pass_start
                else:
                    # One space alone cannot finish: leave it out of this rotation (marked unavailable
                    # below); the next rotation tries it again.
                    self._skipped_spaces.add(self._pass_first)
                    self._rotation_after = self._pass_start
                self._pass_open = False
                self.last_snapshot = self.writer._now()-timedelta(seconds=SNAPSHOT_SECONDS)
            # A failure before a batch opened (the catalog read itself) during an unfinished rotation
            # (#3845): the cursor is kept, earlier observations stay valid and the next cycle retries.
            # A first-ever failure (no rotation started) keeps the hourly schedule.
            continuing = not interrupted and self._rotation_open
            if continuing:
                self.last_snapshot = self.writer._now()-timedelta(seconds=SNAPSHOT_SECONDS)
            spaces = {r['space'] for r in self.rows.values() if self._current(r)}
            inventory = set(spaces)
            if interrupted or continuing:
                # Only the interrupted batch's inventory is uncertain: spaces observed by earlier passes
                # keep their proof, even with retained operation rows (sources stay uncertain for all rows).
                inventory = set(self._pass_spaces) if interrupted else set()
                spaces.update(inventory)
            else:
                spaces.update(self.inventory_spaces)
                spaces.update(k[1] for k in self.samples if k[0] in ('space','source'))
                inventory = spaces
            for space in spaces:
                self._source(space,'long_document',False)
                self._source(space,'long_archive',False)
            for space in inventory:
                self._inventory_unavailable(space,self.writer._now())

    async def _cycle(self):
        now = self.writer._now()
        if not self.restored:
            await self.restore()
        for key, row in list(self.rows.items()):
            if not self._current(row):
                self.rows.pop(key, None)
                self.bindings.pop(key, None)
                self.failed_here.pop(key, None)
                self.archive_jobs.pop(key, None)
                self.archive_counts.pop(key, None)
                self.need_status.discard(key)
            elif (row['state'] in rec.ACTIVE_STATES and time_value(row.get('queued_at'))
                  and rec.parse_time(row['queued_at']) < now-timedelta(days=self.writer.retention_days)):
                self._revise(row,state='unknown',reason='observation_expired')
                self.need_status.discard(key)
        poll = self.last_poll is None or (now-self.last_poll).total_seconds() >= OBSERVER_SECONDS
        sample = self.last_snapshot is None or (now-self.last_snapshot).total_seconds() >= SNAPSHOT_SECONDS
        if not poll and not sample:
            return
        if poll:
            self.last_poll = now
        if sample:
            self.last_snapshot = now
        groups = {}
        active = [r for r in self.rows.values() if r['state'] in rec.ACTIVE_STATES
                  or (r['family']=='long_archive' and self.archive_jobs.get(self._key(r)))]
        for row in active if poll else []:
            # Backlog receipts with no admitted Graph job need no network resolution.
            if row['family']=='long_archive' and not self.archive_jobs.get(self._key(row)):
                continue
            try:
                separate = row['family']=='long_archive' and row['measures'].get('archive_separate',True)
                resolved = await self._target(row['space'],separate)
                if not self._current(row):
                    continue
                row = self.rows[self._key(row)]
                if resolved is None:
                    self._source(row['space'],row['family'],False)
                    continue
                target,client,memory,*pin = resolved
                if row['destination'] is not None and row['destination'] != target:
                    self._revise(row,state='unknown',reason='destination_changed')
                    continue
                if row['destination'] is None:
                    row = self._revise(row,destination=target)
                group = groups.setdefault(target,[client,memory,[],False,[]])
                group[2].append(row)
                if pin and pin[0] is not None:
                    group[4].append(pin[0])
            except asyncio.CancelledError:
                raise
            except Exception:
                self._source(row['space'],row['family'],False)
        if sample:
            if not await self._snapshots(now,groups):
                # The rotation has spaces left: the next cycle continues, not the next hour.
                self.last_snapshot = now-timedelta(seconds=SNAPSHOT_SECONDS)
        for target,(client,memory,rows,stats,pins) in groups.items():
            calls = [('memory_list',{})] if pins else []
            document_rows = [r for r in rows if r['family']=='long_document']
            archive_rows = [r for r in rows if r['family']=='long_archive' and self.archive_jobs.get(self._key(r))
                            and (r['state'] in rec.TERMINAL_STATES or not self.archive_jobs[self._key(r)] <= self.archive_counts.get(self._key(r),{}).keys())]
            if document_rows or archive_rows:
                calls.extend(('ingest_job_list',dict(memory_id=memory,limit=PAGE_SIZE,offset=i*PAGE_SIZE)) for i in range(HISTORY_PAGES))
            if document_rows:
                calls.extend(('document_list',dict(memory_id=memory,limit=PAGE_SIZE,offset=i*PAGE_SIZE)) for i in range(HISTORY_PAGES))
            lookup = sorted((r for r in document_rows if self._key(r) in self.need_status),key=lambda r:r['op'])
            if lookup:
                offset = self.status_cursor%len(lookup)
                lookup = (lookup[offset:]+lookup[:offset])[:MAX_STATUS_LOOKUPS]
                self.status_cursor += len(lookup)
                calls.extend(('ingest_job_status',dict(job_id=r['op'].split(':',1)[1],expected_memory_id=memory)) for r in lookup)
            if stats:
                calls.append(('memory_stats',dict(memory_id=memory)))
            if not calls:
                continue
            try:
                results = await asyncio.wait_for(client.call_tools_batch(calls),NETWORK_SECONDS)
                if type(results) is not list or len(results)!=len(calls):
                    raise ValueError('invalid_batch')
                if pins:
                    listing = results.pop(0)
                    memories = listing.get('memories') if type(listing) is dict and listing.get('status')=='ok' else None
                    if type(memories) is not list:
                        raise ValueError('archive_unverified')
                    matches = [m for m in memories if type(m) is dict and m.get('memory_id',m.get('id'))==memory]
                    if len(matches)!=1 or any(p['remote_created_at']!=matches[0].get('created_at') for p in pins):
                        raise ValueError('archive_unverified')
                    ontology = matches[0].get('ontology')
                    if ontology!='general' and not (type(ontology) is str and re.fullmatch(r'auto_[0-9a-f]{16}',ontology)):
                        raise ValueError('archive_unverified')
                lookup_start = HISTORY_PAGES*(1+int(bool(document_rows)))
                status_by_id = {r['op'].split(':',1)[1]:result for r,result in zip(lookup,results[lookup_start:lookup_start+len(lookup)])}
                if document_rows:
                    self._jobs(document_rows,results[:HISTORY_PAGES],results[HISTORY_PAGES:2*HISTORY_PAGES],status_by_id)
                if archive_rows:
                    self._archive_creations(archive_rows,results[:HISTORY_PAGES])
                if stats:
                    self._stats(target,now,results[-1])
                for row in rows:
                    if self._current(row):
                        self._source(row['space'],row['family'],self._key(row) not in self.need_status)
            except asyncio.CancelledError:
                raise
            except Exception:
                for row in rows:
                    if self._current(row):
                        self._source(row['space'],row['family'],False)
                if stats:
                    self._stats(target,now,None)
        if self._pass_open:
            self._pass_open = False  # the pass is fully observed
            if self._rotation_after is None:
                self._batch_size = None  # the batch size is restored only once the rotation is complete
                self._rotation_open = False

    def _jobs(self, rows, pages, documents, statuses=None):
        statuses = statuses or {}
        jobs = {}
        complete = all(type(p) is dict and p.get('status')=='ok' and type(p.get('jobs')) is list for p in pages)
        totals = {p.get('total') for p in pages if type(p) is dict and type(p.get('total')) is int}
        for page in pages:
            for job in page.get('jobs', []) if type(page) is dict else []:
                if type(job) is dict and type(job.get('job_id')) is str:
                    jobs[job['job_id']] = job
        complete = complete and len(totals)==1 and len(jobs)==next(iter(totals), -1)
        proofs = {}
        for page in documents:
            if type(page) is dict and page.get('status')=='ok':
                for doc in page.get('documents', []):
                    if type(doc) is dict and type(doc.get('last_ingest_job_id')) is str:
                        proofs[doc['last_ingest_job_id']] = doc
        for row in rows:
            if not self._current(row):
                continue
            row = self.rows[self._key(row)]
            job_id = row['op'].split(':',1)[1]
            job = jobs.get(job_id) or statuses.get(job_id)
            not_found = type(job) is dict and job.get('status')=='not_found'
            if job is None or not_found:
                if not complete and not not_found:
                    self.need_status.add(self._key(row))
                    self._source(row['space'],row['family'],False,limited=True)
                    continue
                self.need_status.discard(self._key(row))
                doc = proofs.get(job_id, {})
                succeeded = doc.get('ingestion_status')=='succeeded'
                self._revise(row, state='succeeded' if succeeded else 'unknown',
                             reason=None if succeeded else 'graph_history_lost',
                             finished_at=time_value(doc.get('ingested_at')) if succeeded else None)
                continue
            self.need_status.discard(self._key(row))
            state = job.get('status')
            if state not in ('queued','running','succeeded','failed','cancelled','skipped','changed_skipped'):
                self._source(row['space'],row['family'],False)
                continue
            state = 'skipped' if state=='changed_skipped' else state
            measures = {**row['measures'],
                'created_entities': count(job.get('created_entities')) if state in rec.TERMINAL_STATES else None,
                'created_relations': count(job.get('created_relations')) if state in rec.TERMINAL_STATES else None}
            self._revise(row, state=state, started_at=time_value(job.get('started_at')),
                         finished_at=time_value(job.get('finished_at')),
                         error='ingest_failed' if state=='failed' else None, measures=measures)

    def _archive_creations(self, rows, pages):
        if not all(type(p) is dict and p.get('status')=='ok' and type(p.get('jobs')) is list for p in pages):
            for row in rows:
                self._source(row['space'],row['family'],False)
            return
        jobs = {j['job_id']:j for p in pages for j in p['jobs']
                if type(j) is dict and type(j.get('job_id')) is str}
        for row in rows:
            if not self._current(row):
                continue
            key = self._key(row)
            row = self.rows[key]
            counts = self.archive_counts.setdefault(key,{})
            for job_id in self.archive_jobs[key]:
                job = jobs.get(job_id,{})
                if job.get('status') in rec.TERMINAL_STATES:
                    entities,relations = count(job.get('created_entities')),count(job.get('created_relations'))
                    if entities is not None and relations is not None:
                        counts[job_id] = (entities,relations)
            if self.archive_jobs[key] <= counts.keys():
                self._revise(row, measures={**row['measures'],
                    'created_entities':sum(pair[0] for pair in counts.values()),
                    'created_relations':sum(pair[1] for pair in counts.values())})
                if row['state'] in rec.TERMINAL_STATES:
                    self.archive_jobs.pop(key,None)
                    self.archive_counts.pop(key,None)
            elif row['state'] in rec.TERMINAL_STATES:
                # One bounded observation after completion. Queue loss means
                # unknown creations, never a subtraction of graph volumes.
                self.archive_jobs.pop(key,None)
                self.archive_counts.pop(key,None)

    def _inventory_unavailable(self, space, now, *, binding=None):
        self._sample(('space',space),now,dict(archive_inventory_available=False,
            archive_pending=None,archive_oldest_at=None,archive_blocked=None,
            archive_retrying=None),space=space,binding=binding)

    async def _snapshots(self, now, groups):
        from ..mid_archive import pending_prefix, validate_record
        inventory = getattr(self.writer, 'inventory', None)
        if inventory is None:
            raise ValueError('space_inventory_unavailable')
        # The shared catalog inventory (OP5): no root LIST or metadata GET here.
        known = await inventory.spaces()
        self._seed_inventory()
        spaces = []
        for space in sorted(known):
            # Catalog rows are Hivemind spaces only (never Graph document
            # roots). Without a usable creation time the space is unverified.
            created = known[space]
            if type(created) is not str:
                self._source(space,'long_archive',False)
                self._source(space,'long_document',False)
                self._inventory_unavailable(space,now)
                continue
            spaces.append((space,{'created_at': created}))
        # Absent, invalid or out-of-envelope spaces lose prior proof even if
        # their sample keys were evicted. This also bounds membership over time.
        for space in self.inventory_spaces - {space for space,_ in spaces}:
            self._inventory_unavailable(space,now)
        # Rotation (#3752): at most MAX_SPACES spaces per pass, in id order after the previous
        # pass's last space; spaces outside this pass keep their previous observation. A full
        # rotation takes ceil(spaces / MAX_SPACES) cycles of CYCLE_SECONDS, then waits for the
        # hourly pass: 150 spaces = 2 cycles, 1,000 spaces = 10 cycles.
        waiting = [item for item in spaces if (self._rotation_after is None or item[0]>self._rotation_after)
                   and item[0] not in self._skipped_spaces]
        size = min(MAX_SPACES,self._batch_size or MAX_SPACES)
        batch = waiting[:size]
        complete = len(waiting)<=size
        self._pass_open, self._pass_start, self._rotation_open = True, self._rotation_after, True
        self._pass_first, self._pass_size = batch[0][0] if batch else None, len(batch)
        self._pass_spaces = tuple(space for space,_ in batch)
        for space,meta in batch:
            bound = self.writer.registry.binding(space)
            try:
                entries = await self.writer._storage.list_objects(pending_prefix(space),max_keys=MAX_PENDING+1)
                if len(entries)>MAX_PENDING:
                    raise ValueError('inventory_limit')
                pending = []
                for entry in entries:
                    key = entry['Key']
                    record = validate_record(await self.writer._storage.get_json(key),space,key)
                    if meta.get('created_at')!=record['space_created_at'] or self.writer.registry.binding(space)[0]!=bound[0]:
                        raise ValueError('identity_changed')
                    pending.append(record)
                    self.archive(space,record)
                if self.writer.registry.binding(space)[0]!=bound[0]:
                    raise ValueError('identity_changed')
                # Local MID discovery is independent of Graph provisioning.
                gauges = dict(archive_inventory_available=True,archive_pending=len(pending),
                    archive_oldest_at=min((time_value(r['created_at']) for r in pending),default=None),
                    archive_blocked=sum(bool(r.get('error')) for r in pending),
                    archive_retrying=sum(r['failures']>0 for r in pending))
                # LIST absence is not an ACK. The projector may be awaiting
                # a DELETE response whose effect the inventory already sees.
                self._sample(('space',space),now,gauges,space=space,binding=bound)
                self._source(space,'long_archive',True)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._source(space,'long_archive',False,limited=str(error)=='inventory_limit')
                self._inventory_unavailable(space,now,binding=bound)
            for archive in (False,True):
                try:
                    resolved = await self._target(space,archive)
                    if resolved:
                        target,client,memory,*pin = resolved
                        group = groups.setdefault(target,[client,memory,[],False,[]])
                        group[3] = True
                        if pin and pin[0] is not None:
                            group[4].append(pin[0])
                    else:
                        self._source(space,'long_archive' if archive else 'long_document',False)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self._source(space,'long_archive' if archive else 'long_document',False)
        # The pass stays open until _cycle has observed the Graph targets of the batch.
        self._rotation_after = None if complete else batch[-1][0]
        if complete:
            self._skipped_spaces.clear()
        return complete

    def _stats(self, target, now, result):
        ok = type(result) is dict and result.get('status')=='ok'
        gauges = {name:count(result.get(source)) if ok else None for name,source in
                  [('documents','document_count'),('entities','entity_count'),('relations','relation_count')]}
        self._sample(('destination',target), now, gauges, destination=target)

    def _sample(self, key, now, gauges, **scope):
        if key[0]=='space' and 'archive_inventory_available' in gauges:
            if gauges['archive_inventory_available'] is True:
                self.inventory_spaces.add(key[1])
            else:
                self.inventory_spaces.discard(key[1])
        previous = self.samples.get(key)
        if previous is None or previous[0] != gauges or previous[1].date()!=now.date():
            sample = key[2]+"_source" if key[0]=="source" else ("long_archive_backlog" if key[0]=="space" else "long_destination")
            self.writer.emit(rec.snapshot, as_of=now, gauges=gauges, sample=sample, **scope)
            if key not in self.samples and len(self.samples)>=MAX_SAMPLES:
                oldest=min(self.samples,key=lambda k:self.samples[k][1])
                self.samples.pop(oldest)
            self.samples[key] = (gauges,now)

    async def run(self):
        while True:
            try:
                await self.cycle()
            except asyncio.CancelledError:
                raise
            except Exception:
                for row in list(self.rows.values()):
                    if self._current(row):
                        self._source(row['space'],row['family'],False)
            await asyncio.sleep(OBSERVER_SECONDS)
