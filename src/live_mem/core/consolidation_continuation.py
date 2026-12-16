"""Continue one native selection using the journal and indexed store receipts."""
import json
import logging
from datetime import datetime, timezone
from uuid import UUID, uuid5

from hivemind_authority.consolidation_continuation import validate
from hivemind_authority.loader import offload_read

from .control_errors import ControlError
from .consolidation_journal import Journal, digest

logger = logging.getLogger(__name__)


class ConsolidationContinuation:
    def __init__(self, storage, row, checkpoint, retain):
        self.storage, self.row, self.retain = storage, row, retain
        self.value = validate(checkpoint, row['space_id'])
        self.source_hashes = {} if self.value['selection'] is None else dict(self.value['selection']['sources'])
        self.active = True

    def _refuse(self, code, check, *, key=None, marker=None, event=None):
        """Stop this attempt with one bounded, content-free line naming the check (#3192)."""
        space = self.row.get('space_id', '')
        if key is not None and key.startswith(space + '/'):
            key = key[len(space) + 1:]
        logger.warning('Consolidation continuation refused: space=%s job=%s attempt=%s check=%s key=%s '
                       'marker=%s event=%s code=%s', space, self.row.get('job_id', '-'),
                       self.row.get('attempts', '-'), check, key or '-', marker or '-', event or '-', code)
        raise ControlError(code)

    async def revalidate(self):
        from .job_identity import restore_job_identity
        runtime = self.storage.adapter.runtime
        work = json.loads(self.row['payload'])['work']
        identity = await restore_job_identity(runtime, work['identity'], self.row['space_id'], work['selected'],
                                              job=dict(work, kind=self.row.get('kind')))
        if identity != self.storage.identity:
            self._refuse('control_authority', 'job_identity')

    async def save(self, operation, amount):
        await self.revalidate()
        self.value = await self.retain(operation, amount)
        if operation == 'selection':
            self.source_hashes = dict(self.value['selection']['sources'])
        await self.storage.guard()

    def holds(self, record):
        # A unit partly consumed before this job (#3192) still proves the
        # sources this job removes, so any selected note keeps its marker.
        return self.active and bool(self.source_hashes) and any(n['key'] in self.source_hashes for n in record['notes'])

    async def release_completed_markers(self):
        """Retire this selection's applied markers after the full result is durable."""
        from .write_sink import DirectLocalWriteSink

        self.active = False
        space = self.row['space_id']
        sink = DirectLocalWriteSink(storage=self.storage.adapter.runtime.storage, space_id=space)
        journal = Journal(self.storage, space, sink._assert_mutation_allowed)
        for marker in await journal._pending():
            if not any(self.source_hashes.get(key) == sha for key, sha in marker['sources']):
                continue
            record = await journal.record(marker['consolidation_id'])
            if record is None or journal.marker(record) != marker or not await journal.consumed(record):
                self._refuse('control_recovery_required', 'marker_unconsumed', marker=marker['consolidation_id'])

    def can_retry(self, result):
        from hivemind_authority.job_diagnostics import safe_diagnostic
        if (not self.active or not self.source_hashes or self.row['attempts'] >= 3
                or type(result) is not dict or result.get('status') not in ('partial', 'error')
                or result.get('failure_reason') in ('batch_budget_exhausted', 'batch_budget_invalid')):
            return False
        stop = safe_diagnostic(result.get('diagnostic'))
        # The diagnostic only stops a retry; it never authorizes continuation.
        # Claim and the native proofs must admit every following attempt anew.
        return stop is None or stop['category'] not in ('permanent', 'intervention')

    def _bound(self, row, ref, key):
        """Whether an audit row describes exactly this job's recorded receipt."""
        try:
            detail = json.loads(row['detail'])
            incarnation = json.loads(self.row['payload'])['work']['identity']['space_created_at']
        except (TypeError, ValueError, KeyError):
            return False
        return (row['action'] == 'mid.write' and row['target_kind'] == 'object' and row['target_id'] == key
                and type(detail) is dict
                and detail.get('job_id') == self.row['job_id']
                and detail.get('job_term') == ref['job_term']
                and detail.get('space_incarnation') == incarnation
                and detail.get('attempt_id') == ref['attempt_id']
                and detail.get('content_sha256') == ref['sha256']
                and detail.get('effect') == ref['operation'])

    def _settled(self, q, ref, key):
        """The settled outcome of one receipt, or the check that refuses it.

        The continuation accepts exactly the settlements the authority already
        accepts for a worker effect (#3192): the producer's own outcome, the
        restart reconciliation's ``takeover`` refusal, and the operator's
        audited decision on the pending attempt.
        """
        from hivemind_authority.audit import operator_settlement
        event = q.audit_event(ref['event_id'])
        if event is not None:
            if event['outcome'] != 'committed' or not self._bound(event, ref, key):
                return 'refuse', 'receipt_binding'
            return 'committed', None
        base = UUID(ref['event_id'])
        attempted, uncertain, refused, takeover = (
            q.audit_event(str(uuid5(base, name))) for name in ('attempted', 'uncertain', 'refused', 'takeover'))
        if attempted is None and uncertain is None:
            return 'not_attempted', None
        pending = uncertain or attempted
        try:
            decision = operator_settlement(q.store._db, pending, ref['event_id'])
        except (ValueError, TypeError, KeyError):
            return 'refuse', 'operator_settlement'
        if decision is not None:
            # The decision is bound to the pending row; the pending row must
            # in turn be exactly this job's receipt before it counts here.
            if not self._bound(pending, ref, key):
                return 'refuse', 'receipt_binding'
            return ('committed' if decision['outcome'] == 'committed' else 'operator_refused'), None
        if takeover is not None:
            if takeover['outcome'] != 'refused' or takeover['target_id'] != key:
                return 'refuse', 'receipt_binding'
            return 'refused', None
        if refused is not None and uncertain is None:
            return 'refused', None
        return 'refuse', 'receipt_unsettled'

    async def _receipts(self, key):
        """Each receipt of ``key`` with its settled outcome; an object observation alone is never one."""
        runtime = self.storage.adapter.runtime
        receipts = self.value['effects'].get(key, [])
        def read():
            return runtime.authority.read(None, lambda q: [(ref, self._settled(q, ref, key)) for ref in receipts])
        states = await offload_read(runtime.authority, read)
        for ref, (state, check) in states:
            if state == 'refuse':
                self._refuse('control_recovery_required', check, key=key, event=ref['event_id'])
        await self.storage.guard()
        return [(ref, state) for ref, (state, _check) in states]

    async def _committed(self, key, digest_value=None, *, operation=None):
        """An object observation alone is never an effect outcome."""
        return any(state == 'committed' and (digest_value is None or ref['sha256'] == digest_value)
                   and (operation is None or ref['operation'] == operation)
                   for ref, state in await self._receipts(key))

    async def removed(self, key):
        """This job's DELETE of ``key`` committed, or an operator settled it.

        Callers ask only about an object they observed absent. Storage cannot
        show who removed it; the operator's audited ``refused`` decision on
        this job's DELETE of exactly the selected bytes ends that attempt, so
        nothing of this job is still in flight for the object (#3192).
        """
        expected = self.source_hashes.get(key)
        return any(ref['operation'] == 'delete' and state in ('committed', 'operator_refused')
                   and (expected is None or ref['sha256'] == expected)
                   for ref, state in await self._receipts(key))

    def _own_targets(self):
        """Exact (key, effect, digest) intents this job recorded before its own effects."""
        return {(key, ref['operation'], ref['sha256']) for key, refs in self.value['effects'].items() for ref in refs}

    async def sources(self):
        """Read the admitted cohort; virtual bytes require BOTH existing proofs."""
        selection = self.value['selection']
        if selection is None:
            return None
        await self.revalidate()
        result, missing = [], {}
        for key, expected in selection['sources']:
            content = await self.storage.get(key)
            await self.storage.guard()
            deleted = await self.deleted(key)
            if content is None:
                if not deleted and not await self.removed(key):
                    self._refuse('control_conflict', 'source_absent', key=key)
                missing[key] = expected
            elif deleted or digest(content) != expected or not self.storage.selected_note(content):
                self._refuse('control_conflict', 'source_changed', key=key)
            result.append(dict(key=key, content=content))
        retained, expected_targets = {}, {}
        own = self._own_targets()
        journal = Journal(self.storage, self.row['space_id'])
        markers = sorted(await journal._pending(), key=lambda m: (m['recorded_at'], m['consolidation_id']))
        for marker in markers:
            selected = [key in self.source_hashes for key, _sha in marker['sources']]
            if not any(selected):
                continue
            identifier = marker['consolidation_id']
            record = await journal.record(identifier)
            if record is None:
                self._refuse('control_recovery_required', 'marker_record', marker=identifier)
            outcome = await journal.outcome(record)
            applied = outcome is not None and outcome['application_status'] == 'applied'
            if not applied and not all(selected):
                # Unchanged: a partly selected unfinished unit is refused by
                # the journal's own batch planning.
                continue
            # Later prepared units may supersede an earlier postimage. Check
            # the latest tail once, never each historical intermediate image.
            # An applied unit binds only the postimages this job wrote itself:
            # once a unit is finished, other jobs may rewrite the shared bank,
            # and finishing its sources never reads it (#3192).
            for target in record['writes']:
                if not applied:
                    expected_targets[target['key']] = ((target['before_sha256'], target['after_sha256']), identifier)
                elif (target['key'], 'put', target['after_sha256']) in own:
                    expected_targets[target['key']] = ((target['after_sha256'],), identifier)
            for target in record['deletes']:
                if not applied:
                    expected_targets[target['key']] = ((target['before_sha256'], None), identifier)
                elif (target['key'], 'delete', target['before_sha256']) in own:
                    expected_targets[target['key']] = ((None,), identifier)
            if any(key in missing for key, _sha in marker['sources']):
                if not applied:
                    self._refuse('control_recovery_required', 'unit_unfinished', marker=identifier)
                for note in record['notes']:
                    if note['key'] in missing:
                        raw = note['raw']
                        if (note['key'] in retained or digest(raw) != missing[note['key']]
                                or not self.storage.selected_note(raw)):
                            self._refuse('control_conflict', 'retained_source', key=note['key'], marker=identifier)
                        retained[note['key']] = raw
        if set(retained) != set(missing):
            self._refuse('control_recovery_required', 'source_unproven', key=min(set(missing) - set(retained)))
        for key, (allowed, identifier) in expected_targets.items():
            raw = await self.storage.get(key)
            if (None if raw is None else digest(raw)) not in allowed:
                self._refuse('control_recovery_required', 'expected_target', key=key, marker=identifier)
        from .auth_authorship import source_reference
        for note in result:
            if note['content'] is None:
                note['content'] = retained[note['key']]
            note['size'] = len(note['content'].encode())
            self.storage.note_sources[note['key']] = source_reference(note['key'], note['content'])
        await self.revalidate()
        return result

    async def selection(self, notes, rules, batch_size, budget_plan, *, quarantine=None):
        retained = self.value['selection']
        plan = dict(sources=[[n['key'], digest(n['content'])] for n in notes],
                    rules_sha256=digest(rules), batch_size=batch_size,
                    budget_plan=budget_plan if retained is None else retained['budget_plan'])
        if quarantine:
            plan['quarantined_notes'] = quarantine
        if retained is None:
            await self.save('selection', plan)
        elif plan != retained:
            self._refuse('control_conflict', 'selection_changed')
        else:
            await self.revalidate()
        return plan['budget_plan']

    async def before_effect(self, key, operation, content, etag, attempt):
        selection = self.value['selection']
        space = self.row['space_id']
        if selection is None or (key not in (space + '/_meta.json', space + '/_synthesis.md')
                                  and not key.startswith((space + '/live/', space + '/bank/'))):
            return
        digest_value = digest(content)
        if key.startswith(space + '/live/'):
            if operation != 'delete':
                self._refuse('control_conflict', 'effect_scope', key=key)
            if self.source_hashes.get(key) != digest_value:
                self._refuse('control_conflict', 'effect_source', key=key)
        elif key == space + '/_meta.json' and (operation != 'put' or self.value['metadata'] is None
                or self.value['metadata']['after_sha256'] != digest_value):
            self._refuse('control_conflict', 'effect_metadata', key=key)
        from .short_event import store_audit_event_id
        runtime = self.storage.adapter.runtime
        deployment = runtime.authority_snapshot().deployment['deployment_id']
        event_id = store_audit_event_id(deployment, self.row['space_id'], key, digest_value, 'mid', etag,
                                       operation=operation, attempt_id=attempt)
        await self.save('effect', dict(key=key, receipt=dict(event_id=event_id, attempt_id=attempt,
            job_term=self.row['lease_term'], sha256=digest_value, operation=operation)))

    async def deleted(self, key):
        return await self._committed(key, operation='delete')

    async def written(self, key, content):
        return await self._committed(key, digest(content), operation='put')

    async def finalize_metadata(self, keys):
        from .job_fence import stop_at_boundary
        stop_at_boundary()
        key = self.row['space_id'] + '/_meta.json'
        raw = await self.storage.get(key)
        await self.storage.guard()
        if raw is None:
            self._refuse('control_conflict', 'metadata_absent', key=key)
        meta = json.loads(raw)
        current_sha = digest(raw)
        old = self.value['metadata']
        if old is not None:
            committed = await self._committed(key, old['after_sha256'])
            if current_sha == old['after_sha256'] and committed:
                if old['processed'] == keys:
                    return
                if keys[:len(old['processed'])] != old['processed']:
                    self._refuse('control_conflict', 'metadata_processed', key=key)
            elif current_sha != old['before_sha256'] or committed:
                self._refuse('control_recovery_required', 'metadata_diverged', key=key)
            elif old['processed'] != keys:
                # Complete the preceding exact metadata effect first.
                await self.finalize_metadata(old['processed'])
                return await self.finalize_metadata(keys)
        from .consolidator import _normal_metadata_counters_are_valid
        if not _normal_metadata_counters_are_valid(meta):
            self._refuse('control_conflict', 'metadata_counters', key=key)
        stamp = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z') if old is None else old['stamp']
        base_count = meta.get('consolidation_count', 0) if old is None else old['baseline_count']
        base_notes = meta.get('total_notes_processed', 0) if old is None else old['baseline_notes']
        meta.update(last_consolidation=stamp, consolidation_count=base_count + 1,
                    total_notes_processed=base_notes + len(keys))
        after = json.dumps(meta, ensure_ascii=False, indent=2)
        planned = dict(baseline_count=base_count, baseline_notes=base_notes, stamp=stamp, processed=keys,
                       before_sha256=current_sha, after_sha256=digest(after))
        if old is None or old['processed'] != keys:
            await self.save('metadata', planned)
        elif planned['after_sha256'] != old['after_sha256']:
            self._refuse('control_conflict', 'metadata_plan', key=key)
        await self.storage.put(key, after, 'application/json')
        if await self.storage.get(key) != after or not await self._committed(key, digest(after)):
            self._refuse('control_recovery_required', 'metadata_readback', key=key)
