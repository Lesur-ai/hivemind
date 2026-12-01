"""Online maintenance for an installed, controlled Core/Graph deployment.

The installed control lock linearizes admission with closure. This is not proof
of exclusion of external writers, nor an alternative to the strict IAM profile.
Unknown effects remain durable and cannot be cleared by time or process death.
"""
from contextlib import contextmanager, asynccontextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
import asyncio
import fcntl
import os
import sys
import time
from datetime import datetime, timezone
from uuid import uuid4

from . import maintenance as m

KINDS = {'read': 0, 'short': 1, 'mutation': 2}
MODES = {'background': 1, 'all': 2, 'cutover': 3}
MAX_ACTIVE = 128
MAX_CONTROLLERS = 16
CURRENT = ContextVar('selective_maintenance_operation', default=None)
REMOTE_PARENT = ContextVar('selective_maintenance_remote_parent', default=None)
# The exact ticket that was open when an executor effect was dispatched. Set
# only in that effect's private context copy, by effect_context.
DISPATCHED = ContextVar('selective_maintenance_dispatched', default=None)
PARENT_HEADER = 'X-Hivemind-Maintenance-Parent'


@dataclass(eq=False, repr=False)
class Ticket:
    gate: object
    identifier: str
    kind: str
    scope: str
    closed: bool = False


def _require(condition):
    if not condition:
        raise m.MaintenanceError('maintenance_document')


def _scope(value):
    try:
        valid = (type(value) is str and 1 <= len(value.encode()) <= 128
                 and (value == '*' or all(c.isascii() and (c.isalnum() or c in '_-') for c in value)))
    except UnicodeError:
        valid = False
    if not valid:
        raise m.MaintenanceError('maintenance_input')
    return value


def _overlap(left, right):
    return '*' in left or '*' in right or bool(set(left) & set(right))


def _effect_unknown(done):
    if done.cancelled():
        return True
    error = done.exception()
    if error is None:
        return False
    # Preserve the native Root producer's explicit SDK condition-refusal
    # contract. Do not reinterpret arbitrary backend strings as non-effect.
    exact = getattr(sys.modules.get('live_mem.core.exact_io'), 'ExactStorageIOError', None)
    return not (type(error) is exact and error.args == ('exact_io_condition_failed',))


def _dispatched(parent):
    """This effect's worker runs under the handle that was open at dispatch.

    A registry lane item returns the handle of a put it does not await, then
    releases its ticket, possibly while the worker is already admitting the
    effect. Whether the handle is closed at that instant is therefore a race;
    only "open at dispatch" decides. That exact object is resolved by its root
    identifier: admit still requires the root's durable row to be live, known
    and local, under the same lock as the release.
    """
    return isinstance(parent, Ticket) and DISPATCHED.get() is parent


class SelectiveMaintenance:
    def __init__(self, installation):
        self.installation = installation
        self.startup = None

    def _check_pending(self):
        try:
            fd = self.installation.file('admission.pending')
        except FileNotFoundError:
            return
        except OSError:
            raise m.MaintenanceError('maintenance_recovery_required') from None
        os.close(fd)
        raise m.MaintenanceError('maintenance_recovery_required')

    def _commit(self, state):
        # A counter update whose replace succeeded but fsync failed cannot be
        # retried as if it never happened. Persist uncertainty BEFORE replacing
        # the counters; every process refuses while this marker remains.
        self._check_pending()
        fd = os.open('admission.pending', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=self.installation.fd)
        try:
            os.write(fd, self.installation.binding.encode())
            os.fsync(fd)
            if hasattr(fcntl, 'F_FULLFSYNC'):
                fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
        finally:
            os.close(fd)
        os.fsync(self.installation.fd)
        self.installation.write('admission.json', state)
        # The controller update is positively durable now. Cleanup failure may
        # retain a refusal marker; it never replays a controller transition.
        try:
            os.unlink('admission.pending', dir_fd=self.installation.fd)
            os.fsync(self.installation.fd)
        except OSError:
            pass

    def _load_control(self):
        fd = self.installation.file('admission.json')
        try:
            control = m.read(fd)
        finally:
            os.close(fd)
        self._validate(control)
        _require(all(r['unknown'] and not r['references'] for r in control['active'].values()))
        return control

    def _persist_retired(self, state):
        # Uncertainty-only changes never reopen/close a controller. If their
        # atomic durable replacement is interrupted, ACTIVE role receipts force
        # conservative inheritance; no controller transaction marker is needed.
        control = self._load_control()
        if control['controllers'] != state['controllers']:
            raise m.MaintenanceError('maintenance_conflict')
        retired = self._retired(state)
        if control['active'] != retired:
            self.installation.write('admission.json', dict(control, active=retired))

    def _load_locked(self, *, repair_work=False):
        control = self._load_control()
        try:
            fd = self.installation.file('work.json')
            try:
                work = m.read(fd)
            finally:
                os.close(fd)
            self._validate(work)
            _require(not work['controllers'])
        except (FileNotFoundError, m.MaintenanceError) as error:
            if (not repair_work or isinstance(error, m.MaintenanceError)
                    and str(error) != 'maintenance_document'):
                raise m.MaintenanceError('maintenance_document') from None
            # Only volatile counters are rebuilt. The controller and every
            # durable role receipt were verified; active never becomes clean.
            work = dict(version=1, controllers={}, active={})
            for role in ('core', 'graph'):
                receipt = self.installation.document(role+'.json')
                if receipt['status'] == 'active':
                    work['active'][str(uuid4())] = dict(role=role, owner=receipt['owner'],
                        kind='mutation', scopes=['*'], references=0, unknown=True, submitted=True)
            self.installation.write('work.json', work)
        # Retired uncertainties are authoritative in the durable control file.
        # Losing volatile counters must never lose a prior scoped uncertainty.
        return dict(control, active={**work['active'], **control['active']})

    def _write_work(self, state):
        work = dict(version=1, controllers={}, active=state['active'])
        if len(m.encoded(work)) > 65536:
            raise m.MaintenanceError('maintenance_capacity')
        self.installation.write_work(work)

    def _start_owner_locked(self, role, owner):
        """Whole startup registration, while the factory owns control.lock."""
        self._check_pending()
        state = self._load_locked(repair_work=True)
        # A held controller permits observational cold startup only. Actual
        # hidden startup writes must still gain ordinary mutation admission.
        kind = 'read' if state['controllers'] else 'mutation'
        identifier = str(uuid4())
        state['active'][identifier] = dict(role=role, owner=owner, kind=kind,
            scopes=['*'], references=1, unknown=False, submitted=False)
        self._write_work(state)
        return Ticket(self, identifier, kind, '*')

    def _inherit_owner_locked(self, role, owner):
        """The durable active role receipt makes a lost work file unclean."""
        self._check_pending()
        state = self._load_locked(repair_work=True)
        # No process is allowed to certify the prior owner's pending work.
        # Collapse it to one unknown deployment-wide summary, never a clean cut.
        for identifier, row in tuple(state['active'].items()):
            if row['role'] == role and row['owner'] == owner:
                del state['active'][identifier]
        state['active'][str(uuid4())] = dict(role=role, owner=owner, kind='mutation',
            scopes=['*'], references=0, unknown=True, submitted=True)
        self._persist_retired(state)
        self._write_work(state)

    @staticmethod
    def _retired(state):
        return {key: row for key, row in state['active'].items() if row['unknown'] and not row['references']}

    @contextmanager
    def _state(self, *, write=False, wait=True):
        i = self.installation
        lock = i.file('control.lock')
        try:
            deadline = time.monotonic() + 5.0
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise m.MaintenanceError('maintenance_pending') from None
                    time.sleep(0.001)
            self._check_pending()
            state = self._load_locked()
            before_control = m.encoded(state['controllers'])
            before_retired = m.encoded(self._retired(state))
            before_work = m.encoded(state['active'])
            yield state
            if write:
                if before_control != m.encoded(state['controllers']):
                    self._commit(dict(state, active=self._retired(state)))
                elif before_retired != m.encoded(self._retired(state)):
                    self._persist_retired(state)
                if before_work != m.encoded(state['active']):
                    self._write_work(state)
        finally:
            os.close(lock)

    def assert_settled(self, role, owner):
        with self._state() as state:
            if any(r['role'] == role and r['owner'] == owner and r['references']
                   for r in state['active'].values()):
                raise m.MaintenanceError('maintenance_unclean')
            # A clean PROCESS receipt is not a clean memory certificate.
            # Unknowns remain durable and block overlapping capture/offline use.
            self._persist_retired(state)
            if self._retired(state):
                # An earlier replacement may have succeeded but reported a
                # flush failure. Re-confirm the existing file's durability
                # before publishing CLEAN, without rewriting it or creating a
                # controller-transaction marker.
                fd = self.installation.file('admission.json')
                try:
                    os.fsync(fd)
                    if hasattr(fcntl, 'F_FULLFSYNC'):
                        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
                    os.fsync(self.installation.fd)
                finally:
                    os.close(fd)
            # Flush the settled snapshot before a durable clean role receipt:
            # a later power loss cannot revive pre-release work for this owner.
            self.installation.write('work.json', dict(version=1, controllers={}, active=state['active']))

    def _validate(self, state):
        try:
            _require(type(state) is dict and set(state) == {'version', 'binding', 'controllers', 'active'})
            _require(type(state['version']) is int and state['version'] == 1)
            _require(state['binding'] == self.installation.binding)
            _require(type(state['controllers']) is dict and len(state['controllers']) <= MAX_CONTROLLERS)
            _require(type(state['active']) is dict and len(state['active']) <= MAX_ACTIVE + 34)
            for identifier, row in state['controllers'].items():
                m.operation_id(identifier)
                _require(type(row) is dict and set(row) == {'scopes', 'mode'})
                _require(row['mode'] in MODES)
                _require(type(row['scopes']) is list and 1 <= len(row['scopes']) <= 16)
                _require(len(row['scopes']) == len(set(row['scopes'])))
                for scope in row['scopes']:
                    _scope(scope)
            controllers = list(state['controllers'].values())
            for index, left in enumerate(controllers):
                _require(not any(_overlap(left['scopes'], right['scopes']) for right in controllers[index+1:]))
            for identifier, row in state['active'].items():
                m.operation_id(identifier)
                _require(type(row) is dict and set(row) == {'role', 'owner', 'kind', 'scopes', 'references', 'unknown', 'submitted'})
                _require(row['role'] in ('core', 'graph') and row['kind'] in KINDS)
                m.operation_id(row['owner'])
                _require(type(row['references']) is int and 0 <= row['references'] <= 4096)
                _require(type(row['unknown']) is bool and (row['references'] > 0 or row['unknown']))
                _require(type(row['submitted']) is bool)
                _require(type(row['scopes']) is list and 1 <= len(row['scopes']) <= 16)
                _require(len(row['scopes']) == len(set(row['scopes'])))
                for scope in row['scopes']:
                    _scope(scope)
        except (m.MaintenanceError, KeyError, TypeError, ValueError):
            raise m.MaintenanceError('maintenance_document') from None

    def _owner(self, role, owner):
        if role not in ('core', 'graph'):
            raise m.MaintenanceError('maintenance_input')
        m.operation_id(owner)
        row = self.installation.document(role+'.json')
        if row['owner'] != owner or row['status'] != 'active':
            raise m.MaintenanceError('maintenance_binding')

    def admit(self, role, owner, scope, kind, *, parent=None):
        scope = _scope(scope)
        if type(kind) is not str or kind not in KINDS:
            raise m.MaintenanceError('maintenance_input')
        with self._state(write=True) as state:
            self._owner(role, owner)
            if isinstance(parent, Ticket):
                if parent.closed or parent.gate.installation.binding != self.installation.binding:
                    raise m.MaintenanceError('maintenance_binding')
                parent = parent.identifier
            inherited = None
            promotion = None
            if parent is not None:
                m.operation_id(parent)
                inherited = state['active'].get(parent)
                if inherited is None or inherited['unknown'] or not inherited['references']:
                    raise m.MaintenanceError('maintenance_binding')
                # A read cannot authorize its hidden writes; a SHORT root cannot
                # admit new background work after background admission closed.
                if KINDS[inherited['kind']] < KINDS[kind]:
                    if inherited['kind'] == 'read':
                        promotion = inherited
                    inherited = None
            if self.installation.document('state.json')['status'] != 'serving' and inherited is None:
                raise m.MaintenanceError('maintenance_closed')
            for controller in state['controllers'].values():
                if not _overlap(controller['scopes'], [scope]):
                    continue
                blocked = (controller['mode'] == 'cutover' or kind == 'mutation'
                           or (controller['mode'] == 'all' and kind == 'short'))
                # Only effects belonging to a root admitted before the closure
                # may cross it. A grouped Core/Graph closure names both scopes.
                nested = inherited is not None and _overlap(inherited['scopes'], controller['scopes'])
                if blocked and not nested:
                    raise m.MaintenanceError('maintenance_paused')
            # A read that actually writes becomes an owned mutation for the
            # remainder of its root lifetime. There can be no gap between its
            # first and second SDK writes in which a controller sees it idle.
            if inherited is None and promotion is not None:
                promotion['kind'] = kind
                inherited = promotion
            if inherited is not None:
                if inherited['references'] >= 4096 or (scope not in inherited['scopes'] and len(inherited['scopes']) >= 16):
                    raise m.MaintenanceError('maintenance_capacity')
                inherited['references'] += 1
                if scope not in inherited['scopes']:
                    inherited['scopes'].append(scope)
                identifier = parent
            else:
                if sum(r['references'] > 0 for r in state['active'].values()) >= MAX_ACTIVE:
                    raise m.MaintenanceError('maintenance_capacity')
                identifier = str(uuid4())
                state['active'][identifier] = dict(role=role, owner=owner, kind=kind,
                    scopes=[scope], references=1, unknown=False, submitted=False)
        return Ticket(self, identifier, kind, scope)

    def retain(self, ticket):
        if not isinstance(ticket, Ticket) or ticket.closed or ticket.gate is not self:
            raise m.MaintenanceError('maintenance_binding')
        with self._state(write=True, wait=True) as state:
            row = state['active'].get(ticket.identifier)
            if row is None or row['unknown'] or row['references'] >= 4096:
                raise m.MaintenanceError('maintenance_binding')
            row['references'] += 1
        return Ticket(self, ticket.identifier, ticket.kind, ticket.scope)

    def finish(self, ticket, *, unknown=False):
        if not isinstance(ticket, Ticket) or ticket.closed or ticket.gate is not self or type(unknown) is not bool:
            raise m.MaintenanceError('maintenance_binding')
        with self._state(write=True, wait=True) as state:
            row = state['active'].get(ticket.identifier)
            if row is None or row['references'] < 1:
                raise m.MaintenanceError('maintenance_binding')
            row['references'] -= 1
            row['unknown'] |= unknown and row['submitted'] and row['kind'] != 'read'
            if not row['references']:
                if not row['unknown']:
                    del state['active'][ticket.identifier]
                else:
                    retired = [(key, r) for key, r in state['active'].items()
                               if r['role'] == row['role'] and r['unknown'] and not r['references']]
                    if len(retired) > 16:
                        for key, _ in retired:
                            del state['active'][key]
                        row['scopes'] = ['*']
                        state['active'][ticket.identifier] = row
            # Consume once before replacement: a lost local reply can retain
            # work conservatively, but retry cannot decrement another child.
            ticket.closed = True

    def own(self, ticket, future):
        if not isinstance(future, asyncio.Future) or future.done():
            raise m.MaintenanceError('maintenance_input')
        child = self.retain(ticket)
        self.mark_submitted(ticket)
        def complete(done):
            self.finish(child, unknown=_effect_unknown(done))
        future.add_done_callback(complete)

    def record_unknown(self, ticket):
        with self._state(write=True) as state:
            row = state['active'].get(ticket.identifier)
            if row is None or ticket.closed:
                raise m.MaintenanceError('maintenance_binding')
            row['unknown'] |= row['submitted']

    def mark_submitted(self, ticket):
        if not isinstance(ticket, Ticket) or ticket.closed or ticket.gate is not self:
            raise m.MaintenanceError('maintenance_binding')
        with self._state(write=True, wait=True) as state:
            row = state['active'].get(ticket.identifier)
            if row is None or row['unknown']:
                raise m.MaintenanceError('maintenance_binding')
            row['submitted'] = True

    def _coverage(self):
        live = 0
        settled = True
        for role in ('core', 'graph'):
            row = self.installation.document(role+'.json')
            probe = self.installation.file(role+'.lock')
            held = False
            try:
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held = True
            finally:
                os.close(probe)
            live += held and row['status'] == 'active'
            settled &= ((held and row['status'] == 'active') or (not held and row['status'] == 'clean'))
        return 'verified_live' if live == 2 else 'stopped_or_draining' if settled else 'unverified'

    def _status(self, state, operation=None):
        coverage = self._coverage()
        if operation is None:
            unknown = sum(r['unknown'] and r['kind'] != 'read' for r in state['active'].values())
            return {'state': 'recovery_required' if unknown or coverage == 'unverified' else 'normal' if not state['controllers'] else 'paused',
                    'unknown': unknown,
                    'producer_coverage': coverage,
                    'operations': [dict(operation_id=identifier,
                        **self._status(state, identifier))
                        for identifier in state['controllers']]}
        row = state['controllers'].get(operation)
        if row is None:
            raise m.MaintenanceError('maintenance_conflict')
        active = [r for r in state['active'].values() if _overlap(r['scopes'], row['scopes'])
                  and (row['mode'] == 'cutover' or r['kind'] == 'mutation'
                       or (row['mode'] == 'all' and r['kind'] == 'short'))]
        unknown = sum(r['unknown'] for r in active)
        if unknown or coverage == 'unverified':
            phase = 'recovery_required'
        elif active:
            phase = {'background': 'background_draining', 'all': 'all_write_draining',
                     'cutover': 'cutover_draining'}[row['mode']]
        else:
            phase = {'background': 'background_paused', 'all': 'read_only',
                     'cutover': 'exclusive_cutover'}[row['mode']]
        return dict(state=phase, mode=row['mode'], scopes=list(row['scopes']),
                    pending=len(active)-unknown, unknown=unknown,
                    producer_coverage=coverage,
                    capture_ready=phase == 'read_only' and coverage == 'verified_live',
                    reads_available=row['mode'] != 'cutover' and coverage == 'verified_live')

    @contextmanager
    def _stopped(self):
        """Lock order matches the offline controller; never stop producers here."""
        lock = self.installation.file('control.lock')
        deployment = None
        try:
            deployment = self.installation.file('deployment.lock')
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(deployment, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise m.MaintenanceError('maintenance_pending') from None
            self._check_pending()
            lifecycle = self.installation.document('state.json')
            if lifecycle['status'] == 'maintenance':
                m.operation_id(lifecycle['preparation_id'])
                # Only a REQUEST refused before exclusive acquisition may be
                # abandoned here. An acquired offline operation owns its own
                # recovery/authority protocol even after its process dies.
                try:
                    acquired = self.installation.file('maintenance-acquired-'+lifecycle['preparation_id']+'.json')
                except FileNotFoundError:
                    pass
                else:
                    os.close(acquired)
                    raise m.MaintenanceError('maintenance_closed')
            state = self._load_locked(repair_work=True)
            roles = {role: self.installation.document(role+'.json') for role in ('core', 'graph')}
            yield state, roles
        finally:
            if deployment is not None:
                os.close(deployment)
            os.close(lock)

    def _inventory(self, state, roles):
        snapshot = dict(binding=self.installation.binding, controllers=state['controllers'],
                        active=state['active'], roles=roles,
                        lifecycle=self.installation.document('state.json'))
        return dict(inventory_sha256=m.digest(m.encoded(snapshot)), **snapshot)

    def recovery_inventory(self):
        with self._stopped() as (state, roles):
            return self._inventory(state, roles)

    def recover(self, operation, evidence):
        """Operator adjudication, not a timeout, backend repair or capture proof.

        The authenticated CLI alone supplies a private, reviewed attestation.
        All controlled producers must be stopped; native recovery is untouched.
        """
        m.operation_id(operation)
        if (type(evidence) is not dict or set(evidence) != {
                'version', 'inventory_sha256', 'verified_repaired', 'evidence'}
                or type(evidence['version']) is not int or evidence['version'] != 1
                or not m.hex64(evidence['inventory_sha256']) or evidence['verified_repaired'] is not True
                or type(evidence['evidence']) is not str or not evidence['evidence'].strip()
                or len(evidence['evidence'].encode()) > 4096):
            raise m.MaintenanceError('maintenance_input')
        with self._stopped() as (state, roles):
            snapshot = self._inventory(state, roles)
            if evidence['inventory_sha256'] != snapshot['inventory_sha256']:
                raise m.MaintenanceError('maintenance_conflict')
            if (not state['active'] and not any(r['status'] == 'active' for r in roles.values())
                    and snapshot['lifecycle']['status'] != 'maintenance'):
                raise m.MaintenanceError('maintenance_conflict')
            name = 'recovery-'+operation+'.json'
            # Create-once under control.lock: retain the first attempt even if
            # later writes fail. A retry needs a fresh inventory and decision.
            try:
                fd = self.installation.file(name)
            except FileNotFoundError:
                pass
            else:
                os.close(fd)
                raise m.MaintenanceError('maintenance_conflict')
            receipt = dict(version=1, operation_id=operation,
                recorded_at=datetime.now(timezone.utc).isoformat(), before=snapshot,
                inventory_sha256=evidence['inventory_sha256'], evidence=evidence['evidence'],
                verified_repaired=True)
            if len(m.encoded(dict(receipt, binding=self.installation.binding))) > 65536:
                raise m.MaintenanceError('maintenance_capacity')
            self.installation.write(name, receipt)
            # The audit is durable BEFORE any uncertainty is retired. Keep all
            # controller identities. No configuration/clean receipt is forged.
            state['active'] = {}
            self._persist_retired(state)
            self.installation.write('work.json', dict(version=1, controllers={}, active={}))
            if snapshot['lifecycle']['status'] == 'maintenance':
                self.installation.write('state.json', dict(status='serving', preparation_id=None))
            for role in ('core', 'graph'):
                self.installation.write(role+'.json', self.installation.role_record(role, None, 'unused'))
        return dict(state='recovered_restart_required', operation_id=operation)

    def status(self, operation=None):
        if operation is not None:
            m.operation_id(operation)
        with self._state() as state:
            return self._status(state, operation)

    def parent_scope(self, identifier):
        m.operation_id(identifier)
        with self._state() as state:
            row = state['active'].get(identifier)
            if row is None or row['unknown'] or not row['references']:
                raise m.MaintenanceError('maintenance_binding')
            return row['scopes'][0]

    def pause(self, operation, scopes, mode):
        m.operation_id(operation)
        if type(mode) is not str or mode not in MODES or type(scopes) is not list or not 1 <= len(scopes) <= 16:
            raise m.MaintenanceError('maintenance_input')
        scopes = sorted(set(_scope(s) for s in scopes))
        with self._state(write=True) as state:
            if self.installation.document('state.json')['status'] != 'serving':
                raise m.MaintenanceError('maintenance_closed')
            if self._coverage() == 'unverified':
                raise m.MaintenanceError('maintenance_unclean')
            if any(r['unknown'] and _overlap(r['scopes'], scopes) for r in state['active'].values()):
                # Refuse before closing admission. An existing uncertainty is
                # not permission to trap a previously serving scope in a pause.
                raise m.MaintenanceError('maintenance_unclean')
            prior = state['controllers'].get(operation)
            if prior is not None:
                if prior['scopes'] != scopes or MODES[prior['mode']] > MODES[mode]:
                    raise m.MaintenanceError('maintenance_conflict')
            elif len(state['controllers']) >= MAX_CONTROLLERS or any(
                    _overlap(scopes, r['scopes']) for r in state['controllers'].values()):
                raise m.MaintenanceError('maintenance_conflict')
            state['controllers'][operation] = dict(scopes=scopes, mode=mode)
            return self._status(state, operation)

    def resume(self, operation):
        m.operation_id(operation)
        with self._state(write=True) as state:
            if self.installation.document('state.json')['status'] != 'serving':
                raise m.MaintenanceError('maintenance_closed')
            status = self._status(state, operation)
            if status['pending'] or status['unknown'] or status['producer_coverage'] == 'unverified':
                raise m.MaintenanceError('maintenance_unclean')
            del state['controllers'][operation]
        return {'state': 'normal', 'operation_id': operation}


def serving_gate(role):
    if not os.getenv(m.CONFIG_ENV):
        return None
    owners = [o for o in m._FACTORY_OWNERS if o.role == role and o.window.owns()]
    parent = CURRENT.get()
    accepted = isinstance(parent, Ticket) and (not parent.closed or _dispatched(parent))
    if len(owners) != 1 or (owners[0].sealed and not accepted):
        raise m.MaintenanceError('maintenance_recovery_required')
    gate = SelectiveMaintenance(owners[0].installation)
    startup = getattr(owners[0], 'startup_ticket', None)
    try:
        current_task = asyncio.current_task()
    except RuntimeError:
        current_task = None
    gate.startup = (startup if startup is not None and not startup.closed
                    and current_task is not None and current_task is owners[0].startup_task else None)
    return gate, owners[0].unclean_owner or owners[0].owner_id


def begin_effect(role, scope):
    """Register before physical dispatch, including non-HTTP producers."""
    bound = serving_gate(role)
    if bound is None:
        return None
    gate, owner = bound
    parent = CURRENT.get() or gate.startup
    kind = parent.kind if isinstance(parent, Ticket) and parent.kind != 'read' else 'mutation'
    # Shared registry SDK effects retain the explicitly classified root's
    # logical scope; an unscoped operator mutation remains deployment-wide.
    if scope == '*' and isinstance(parent, Ticket) and parent.kind != 'read':
        scope = parent.scope
    if _dispatched(parent):
        if parent.gate.installation.binding != gate.installation.binding:
            raise m.MaintenanceError('maintenance_binding')
        parent = parent.identifier
    ticket = gate.admit(role, owner, scope, kind, parent=parent)
    try:
        gate.mark_submitted(ticket)
    except BaseException:
        gate.finish(ticket)
        raise
    return ticket


def effect_context(role):
    context = copy_context()
    bound = serving_gate(role)
    if bound is not None and CURRENT.get() is None and bound[0].startup is not None:
        context.run(CURRENT.set, bound[0].startup)
    parent = context.get(CURRENT)
    # Mark only a handle open now: one already released never regains authority.
    if isinstance(parent, Ticket) and not parent.closed:
        context.run(DISPATCHED.set, parent)
    return context


def run_effect(role, scope, call, *, settled_by_owner=False, memory_effect=True):
    """SDK worker owns registration and settlement, off the asyncio loop."""
    ticket = begin_effect(role, scope)
    try:
        result = call()
    except BaseException as error:
        exact = getattr(sys.modules.get('live_mem.core.exact_io'), 'ExactStorageIOError', None)
        known_refusal = type(error) is exact and error.args == ('exact_io_condition_failed',)
        if ticket is not None:
            ticket.gate.finish(ticket, unknown=memory_effect and not settled_by_owner and not known_refusal)
        raise
    else:
        if ticket is not None:
            ticket.gate.finish(ticket)
        return result


def own_effect(ticket, future, *, settled_by_owner=False):
    """The actual SDK future, not its cancelled waiter, settles the admission."""
    if ticket is None:
        return
    def complete(done):
        ticket.gate.finish(ticket, unknown=not settled_by_owner and _effect_unknown(done))
    future.add_done_callback(complete)


def object_scope(key):
    if type(key) is not str or not key or key.startswith('_'):
        return '*'
    return key.split('/', 1)[0]


def retain_current():
    ticket = CURRENT.get()
    return ticket.gate.retain(ticket) if isinstance(ticket, Ticket) else None


def finish_job(ticket, *, unknown=False):
    if ticket is not None and not ticket.closed:
        ticket.gate.finish(ticket, unknown=unknown)


def capture_work(role, *, scope=None, kind=None):
    bound = serving_gate(role)
    if bound is None:
        return None
    gate, owner = bound
    parent = CURRENT.get() or REMOTE_PARENT.get() or gate.startup
    if isinstance(parent, Ticket):
        scope, kind = scope or parent.scope, kind or parent.kind
    elif type(parent) is str and scope is None:
        scope = gate.parent_scope(parent)
    return gate.admit(role, owner, scope or '*', kind or 'mutation', parent=parent)


def spawn_owned(coroutine, *, role='core', scope=None, kind=None):
    """Retain accepted detached mutation work before it can be scheduled."""
    try:
        ticket = capture_work(role, scope=scope, kind=kind)
    except BaseException:
        coroutine.close()
        raise
    if ticket is None:
        return asyncio.create_task(coroutine)
    started = False
    async def run():
        nonlocal started
        started = True
        token = CURRENT.set(ticket)
        try:
            result = await coroutine
        except BaseException:
            # A read can have been promoted by a hidden write. The durable
            # row, rather than this ticket's original kind, decides uncertainty.
            finish_job(ticket)
            raise
        else:
            finish_job(ticket)
            return result
        finally:
            CURRENT.reset(token)
    wrapper = run()
    try:
        task = asyncio.create_task(wrapper)
    except BaseException:
        wrapper.close(); coroutine.close(); finish_job(ticket)
        raise
    def not_started(done):
        if not started:
            coroutine.close()
            finish_job(ticket)
    task.add_done_callback(not_started)
    return task


async def _thread(call, *args, **kwargs):
    worker = asyncio.create_task(asyncio.to_thread(call, *args, **kwargs))
    cancelled = False
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled = True
    value = worker.result()
    if cancelled:
        if isinstance(value, Ticket):
            await asyncio.to_thread(value.gate.finish, value)
        raise asyncio.CancelledError
    return value


@asynccontextmanager
async def operation(role, scope, kind):
    bound = serving_gate(role)
    if bound is None:
        yield None
        return
    gate, owner = bound
    parent = CURRENT.get() or REMOTE_PARENT.get() or gate.startup
    if scope is None and type(parent) is str:
        scope = await _thread(gate.parent_scope, parent)
    ticket = await _thread(gate.admit, role, owner, scope or '*', kind, parent=parent)
    token = CURRENT.set(ticket)
    try:
        yield ticket
    except BaseException:
        await _thread(gate.finish, ticket)
        raise
    else:
        await _thread(gate.finish, ticket)
    finally:
        CURRENT.reset(token)
