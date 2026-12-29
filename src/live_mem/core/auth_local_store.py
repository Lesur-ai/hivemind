"""Local password and TOTP flows backed by authority-store transactions."""
import asyncio
import base64
import hmac
import json
import re
import secrets
from datetime import UTC, timedelta
from functools import wraps
from hashlib import sha256
from uuid import UUID, uuid4, uuid5

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from hivemind_authority.protocol import Audit, StoreError
from hivemind_identity._directory_validation import utc
from hivemind_identity.resource_values import SoftwareSecretReference
from hivemind_identity.values import canonical_uuid

from .auth_browser import hashed
from .auth_email import normalized_email
from hivemind_identity.email import rows_with_email, same_email_key, select_email_row
from hivemind_identity.values import IdentityValidationError
from .auth_oidc_flows import TenantMembershipRequired, _store_call
from .auth_oidc_secrets import encoded as encode
from .control_errors import ControlError

ATTEMPTS, SETUP_SECONDS, WINDOW = 8, 86400, 300
# #2468: operations bound to a live session (step-up, codes, password, replace)
# have their own failure budget per user, held in memory like step-up
# confirmations, so an anonymous failure streak never blocks them.
HELD_OPERATIONS = frozenset(('stepup', 'codes', 'password', 'replace'))
MAX_HELD_FAILURE_USERS = 4096
MAX_LOCAL_PENDING_PER_USER, MAX_LOCAL_PENDING_TOTAL = 5, 1000
MAX_LOCAL_SETUP_TOTAL = 1000
MAX_LOCAL_PRIVATE_NAMES = 3500
MAX_LOCAL_SETUP_PRIVATE_NAMES = 3900
STAMP = '%Y-%m-%dT%H:%M:%S.%fZ'


class LocalChallengeCapacity(ControlError):
    def __init__(self):
        super().__init__('control_capacity')


def _ref(private, challenge_id):
    return SoftwareSecretReference('encrypted_storage', private.store_id, challenge_id,
                                   str(uuid5(UUID(challenge_id), 'store-local-challenge')), 'local_credential')


def _split(value):
    if type(value) is not str or len(value) != 80 or value[36] != '.' or not re.fullmatch(r'[A-Za-z0-9_-]{43}', value[37:]):
        raise ControlError('control_authority')
    canonical_uuid(value[:36])
    return value[:36], value[37:]


def _password(value, minimum=12):
    if type(value) is not str or not minimum <= len(value) <= 1024 or len(value.encode()) > 4096:
        raise ControlError('control_input')


def _totp(seed, code, now, last):
    if type(code) is not str or not re.fullmatch('[0-9]{6}', code):
        return None
    otp = pyotp.TOTP(seed)
    instant = utc(now).replace(tzinfo=UTC)
    current = otp.timecode(instant)
    for offset in (-1, 0, 1):
        step = current + offset
        if step > last:
            candidate = instant + timedelta(seconds=offset * otp.interval)
            if otp.verify(code, for_time=candidate):
                return step
    return None


def _revoke_local_sessions(q, user_id, now):
    """Invalidate only this user's local sessions with a credential change."""
    for scoped in (q, *(q.scoped(t['tenant_id']) for t in q.scan('tenants'))):
        for session in scoped.scan('browser_sessions'):
            if session['user_id'] == user_id and session['auth_profile'] == 'local' and session['revoked_at'] is None:
                scoped.put('browser_sessions', dict(session) | {'revoked_at': now, 'updated_at': now})


def _credential_fingerprint(credential):
    # Counters change during normal authentication; only credential material
    # and its enrollment identity invalidate an in-flight proof.
    fields = ('password_hash', 'totp_secret_enc', 'recovery_codes_hash', 'enrolled_at')
    return sha256(encode({key: credential[key] for key in fields})).hexdigest()


def _reserve_local_challenge(q, row, now):
    pending = [item for item in q.scan('local_challenges')
               if item['operation'] != 'setup' and item['consumed_at'] is None and item['revoked_at'] is None and now < item['expires_at']]
    if (len(pending) >= MAX_LOCAL_PENDING_TOTAL or
            sum(item['user_id'] == row['user_id'] for item in pending) >= MAX_LOCAL_PENDING_PER_USER):
        raise LocalChallengeCapacity()
    q.put('local_challenges', row)


def _bounded(method):
    @wraps(method)
    async def run(self, *args, **kwargs):
        if self.inflight >= 4:
            raise ControlError('control_capacity')
        self.inflight += 1
        async def owned():
            try:
                return await method(self, *args, **kwargs)
            finally:
                self.inflight -= 1
        from hivemind_inference.selective_maintenance import spawn_owned
        task = spawn_owned(owned())
        self.human.tasks.add(task)
        task.add_done_callback(lambda t: (self.human.tasks.discard(t), None if t.cancelled() else t.exception()))
        return await asyncio.shield(task)
    return run


def _later(stamp, seconds):
    return (utc(stamp) + timedelta(seconds=seconds)).strftime(STAMP)


class StoreLocalCredentials:
    def __init__(self, human):
        self.human, self.runtime, self.store = human, human.runtime, human.runtime.authority
        self.hasher = PasswordHasher()
        self.dummy = self.hasher.hash(secrets.token_urlsafe(32))
        self.inflight = 0
        self.held_failures = {}
        if not hasattr(human.store, '_store_local_lifecycle_lock'):
            human.store._store_local_lifecycle_lock = asyncio.Lock()
        self.collect_lock = human.store._store_local_lifecycle_lock

    async def read(self, callback):
        return await _store_call(self.store, self.store.read, None, callback)

    def _held_locked(self, user_id, now):
        entry = self.held_failures.get(user_id)
        return entry is not None and entry[1] is not None and now < entry[1]

    def _held_failure(self, user_id, now):
        """Count one failed proof of a live session's holder; never touches the anonymous lock (#2468).

        At most ATTEMPTS failures within WINDOW seconds of the first one; the
        lock then lasts WINDOW seconds. A committed proof clears the count.
        """
        attempts, until, since = self.held_failures.pop(user_id, (0, None, now))
        if until is not None and now >= until or until is None and now >= _later(since, WINDOW):
            attempts, since = 0, now
        attempts += 1
        until = _later(now, WINDOW) if attempts >= ATTEMPTS else None
        if len(self.held_failures) >= MAX_HELD_FAILURE_USERS:
            # Insertion order is age order: the oldest entry gives way.
            del self.held_failures[next(iter(self.held_failures))]
        self.held_failures[user_id] = (attempts, until, since)

    async def command(self, audit, validate, mutate, *, attempts=3):
        for _ in range(attempts):
            value, version = await self.read(lambda q: (validate(q), q.store_version))
            def apply(q):
                if validate(q) != value:
                    raise ControlError('control_authority')
                return mutate(q, value)
            try:
                return await _store_call(self.store, self.store.transact, None, version, audit, apply)
            except StoreError as exc:
                if str(exc) != 'conflict':
                    raise
        raise StoreError('conflict')

    async def reserve(self, audit, validate, row, *, attempts=3):
        try:
            return await self.command(audit, validate,
                lambda q, _: _reserve_local_challenge(q, row, self.runtime.clock()), attempts=attempts)
        except LocalChallengeCapacity as error:
            from .auth_native import _store_audit_refusal
            await _store_call(self.store, _store_audit_refusal, self.store, self.runtime.clock(),
                audit.actor_kind, audit.actor_id, audit.credential_kind, audit.credential_id,
                audit.action, audit.target_kind, audit.target_id, error)
            raise

    def _seal(self, user_id, value):
        nonce = secrets.token_bytes(12)
        ciphertext = self.human.store.cipher.encrypt(nonce, value.encode(), ('local-totp:' + user_id).encode())
        return base64.urlsafe_b64encode(nonce + ciphertext).decode()

    def _unseal(self, user_id, value):
        try:
            body = base64.b64decode(value, altchars=b'-_', validate=True)
            return self.human.store.cipher.decrypt(body[:12], body[12:], ('local-totp:' + user_id).encode()).decode()
        except Exception:
            raise ControlError('control_state') from None

    async def _collect(self):
        """Retire terminal frames, then prune expired rows after the grace period.

        The caller holds the private-store lifecycle lock, which also covers
        publication. No row is deleted while its frame can still be published.
        """
        now = self.runtime.clock()
        rows = await self.read(lambda q: [dict(r) for r in q.scan('local_challenges')])
        retired = 0
        for row in rows:
            identifier = row['challenge_id']
            if row['sealed_ref'] != identifier:
                raise ControlError('control_state')
            expired = utc(now) >= utc(row['expires_at']) + timedelta(hours=1)
            revoked = row['revoked_at'] is not None and row['revoked_at'] <= now
            terminal = row['consumed_at'] is not None and row['consumed_at'] <= now or revoked
            if not terminal and not expired:
                continue
            ref = _ref(self.human.store, identifier)
            exists = await self.human.private_call(self.human.store.exists, ref)
            if not exists and not expired and not terminal:
                continue
            if exists:
                content = await self.human.private_call(self.human.store.resolve, ref, identifier)
                if sha256(content).hexdigest() != row['sealed_sha256']:
                    raise ControlError('control_state')
            current = await self.read(lambda q: q.get('local_challenges', (identifier,)))
            if current is None or dict(current) != row:
                continue
            if exists:
                await self.human.private_call(self.human.store.retire, ref, identifier)
            if (expired or terminal) and not await self.human.private_call(self.human.store.exists, ref):
                audit = Audit(str(uuid4()), now, 'system', 'local-auth', 'system', 'local-auth',
                              'local_challenge_collect', 'local_challenge', identifier, 'success')
                def validate(q):
                    live = q.get('local_challenges', (identifier,))
                    actual = self.runtime.clock()
                    terminal_at = row['revoked_at'] or row['consumed_at']
                    if (live is None or dict(live) != row or terminal and actual < terminal_at
                            or not terminal and utc(actual) < utc(row['expires_at']) + timedelta(hours=1)):
                        raise ControlError('control_conflict')
                    return dict(live)
                try:
                    await self.command(audit, validate, lambda q, _: q.delete('local_challenges', (identifier,)))
                except ControlError:
                    continue
                except StoreError as error:
                    if str(error) != 'conflict':
                        raise
                    continue
            retired += 1
            if retired == 32:
                break

    async def _stage(self, identifier, content):
        async with self.collect_lock:
            await self._collect()
            row = await self.read(lambda q: q.get('local_challenges', (identifier,)))
            if (row is None or row['sealed_ref'] != identifier or row['sealed_sha256'] != sha256(content).hexdigest()
                    or row['consumed_at'] is not None or row['revoked_at'] is not None
                    or not row['created_at'] <= self.runtime.clock() < row['expires_at']):
                raise ControlError('control_authority')
            def publish_checked(ref, operation, body):
                private = self.human.store
                with private._mutex:
                    _, count = private._inventory()
                    # Publication can temporarily hold both pending and sealed names.
                    limit = MAX_LOCAL_SETUP_PRIVATE_NAMES if row['operation'] == 'setup' else MAX_LOCAL_PRIVATE_NAMES
                    if count + 2 > limit:
                        raise LocalChallengeCapacity()
                    return private.publish(ref, operation, body)
            publication = asyncio.create_task(self.human.private_call(publish_checked, _ref(self.human.store, identifier), identifier, content))
            try:
                await asyncio.shield(publication)
            except asyncio.CancelledError:
                await publication
                raise
            except LocalChallengeCapacity as error:
                from .auth_native import _store_audit_refusal
                await _store_call(self.store, _store_audit_refusal, self.store, self.runtime.clock(),
                    'system', 'local-auth', 'local_challenge', identifier, 'local_challenge_publish', 'user', row['user_id'], error)
                raise
            current = await self.read(lambda q: q.get('local_challenges', (identifier,)))
            if (current is None or dict(current) != dict(row)
                    or not row['created_at'] <= self.runtime.clock() < row['expires_at']):
                raise ControlError('control_authority')

    async def _read_stage(self, row):
        if row['sealed_ref'] != row['challenge_id']:
            raise ControlError('control_state')
        content = await self.human.private_call(self.human.store.resolve, _ref(self.human.store, row['challenge_id']), row['challenge_id'])
        if sha256(content).hexdigest() != row['sealed_sha256']:
            raise ControlError('control_state')
        value = json.loads(content)
        if type(value) is not dict:
            raise ControlError('control_state')
        return value

    @staticmethod
    def _valid_challenge(q, identifier, token, operation, now):
        row = q.get('local_challenges', (identifier,))
        if (row is None or row['operation'] != operation or row['consumed_at'] is not None or row['revoked_at'] is not None
                or not row['created_at'] <= now < row['expires_at'] or row['failed_attempts'] >= ATTEMPTS
                or not hmac.compare_digest(row['secret_hash'], hashed(token))):
            raise ControlError('control_authority')
        if operation == 'setup' and any(other['user_id'] == row['user_id'] and other['operation'] == 'setup'
                and other['created_at'] > row['created_at'] for other in q.scan('local_challenges')):
            raise ControlError('control_authority')
        return dict(row)

    def _challenge(self, identifier, user, operation, token, digest, now, seconds):
        return dict(challenge_id=identifier, user_id=user, operation=operation, sealed_ref=identifier,
            sealed_sha256=digest, secret_hash=hashed(token), failed_attempts=0, created_at=now,
            expires_at=(utc(now) + timedelta(seconds=seconds)).strftime(STAMP), consumed_at=None, revoked_at=None)

    async def admin(self, cookie, csrf, mode, fields):
        # #2761: only a browser operator session with a current step-up; no bearer path.
        from .auth_native import _store_audit_refusal, _store_human_transaction
        from .auth_policy import store_admit, store_current_operator_grant
        required = {'email'} if mode == 'create' else {'email', 'user_id'} if mode == 'bind' else {'user_id'}
        if mode not in ('create', 'bind', 'reset', 'disable') or type(fields) is not dict or set(fields) != required:
            raise ControlError('control_input')
        email = fields.get('email')
        normalized = normalized_email(email) if email is not None else None
        user_id = str(uuid4()) if mode == 'create' else fields['user_id']
        canonical_uuid(user_id) if mode != 'create' else None
        now, challenge_id = self.runtime.clock(), str(uuid4())
        admitted = []
        def confirmed(q, session):
            from types import SimpleNamespace
            values = dict(session_id=session['session_id'], user_id=session['user_id'], expires_at_utc=session['expires_at'])
            if session['auth_profile'] == 'local': values['local_credential_id'] = session['user_id']
            return self.runtime.step_ups.current(SimpleNamespace(**values), self.runtime.clock()) is not None
        def admit(q):
            identity = store_admit(q, 'session', hashed(cookie), now)
            session = q.resolve('session', hashed(cookie))
            grant = store_current_operator_grant(q, session)
            if not hmac.compare_digest(session['csrf_hash'], hashed(csrf)):
                raise ControlError('control_authority')
            admitted[:] = [('user', identity.principal_id, 'session', identity.credential_id)]
            if (identity.tenant_id is None or grant is None or grant['revoked_at'] is not None or not confirmed(q, session)):
                raise ControlError('control_authority')
        try:
            await self.read(admit)
        except ControlError as error:
            if admitted:
                await _store_call(self.store, _store_audit_refusal, self.store, now, *admitted[0],
                                  'local_' + mode, 'user', user_id, error)
            raise
        token = secrets.token_urlsafe(32)
        action = 'local_' + mode
        content = encode({'version': 1})
        digest = sha256(content).hexdigest()
        def create(q, session):
            grant = store_current_operator_grant(q, session)
            tenant = q.default_tenant_id
            tenant_row = None if tenant is None else q.get('tenants', (tenant,))
            if (grant is None or grant['revoked_at'] is not None
                    or mode == 'create' and (tenant_row is None or tenant_row['status'] != 'active')):
                raise ControlError('control_authority')
            setups = [dict(c) for c in q.scan('local_challenges') if c['operation'] == 'setup'
                      and c['consumed_at'] is None and c['revoked_at'] is None and now < c['expires_at']]
            own = [c for c in setups if c['user_id'] == user_id]
            if len(own) > 1 or any(c['created_at'] > now for c in own):
                raise ControlError('control_conflict')
            if mode != 'disable' and not own and len(setups) >= MAX_LOCAL_SETUP_TOTAL:
                raise LocalChallengeCapacity()
            existing = q.get('users', (user_id,))
            credential = q.get('local_credentials', (user_id,))
            if mode == 'create':
                if rows_with_email(q.scan('users'), normalized):
                    raise ControlError('control_conflict')
                q.put('users', dict(user_id=user_id, status='pending', origin='local', email=email, email_normalized=normalized, created_at=now, updated_at=now))
                q.scoped(tenant).put('tenant_members', dict(tenant_id=tenant, user_id=user_id, role='member'))
            elif (existing is None or existing['status'] not in ('active', 'pending')
                    or mode == 'bind' and (credential is not None or not same_email_key(existing['email_normalized'], normalized))
                    or mode in ('reset', 'disable') and credential is None and not own):
                raise ControlError('control_authority')
            for prior in own:
                q.put('local_challenges', prior | {'revoked_at': now})
            if credential is not None:
                q.delete('local_credentials', (user_id,))
                _revoke_local_sessions(q, user_id, now)
            if mode != 'disable':
                q.put('local_challenges', self._challenge(challenge_id, user_id, 'setup', token, digest, now, SETUP_SECONDS))
        await _store_call(self.store, _store_human_transaction, self.store, cookie, csrf, now, str(uuid4()),
                          action, 'user', user_id, create, session_check=confirmed)
        if mode != 'disable':
            await self._stage(challenge_id, content)
        return {'user_id': user_id, **({'access': challenge_id + '.' + token} if mode != 'disable' else {})}

    @_bounded
    async def enroll(self, access, new_password):
        _password(new_password)
        setup_id, token = _split(access)
        now = self.runtime.clock()
        setup = await self.read(lambda q: self._valid_challenge(q, setup_id, token, 'setup', now))
        challenge_id, challenge_token, csrf, seed = str(uuid4()), secrets.token_urlsafe(32), secrets.token_urlsafe(32), pyotp.random_base32()
        password_hash = await asyncio.to_thread(self.hasher.hash, new_password)
        now = self.runtime.clock()
        await self.read(lambda q: self._valid_challenge(q, setup_id, token, 'setup', now))
        payload = dict(version=1, csrf_hash=hashed(csrf), seed=seed, password_hash=password_hash, setup_id=setup_id)
        content = encode(payload)
        digest = sha256(content).hexdigest()
        row = self._challenge(challenge_id, setup['user_id'], 'enroll', challenge_token, digest, now, WINDOW)
        audit = Audit(str(uuid4()), now, 'user', setup['user_id'], 'local_challenge', setup_id,
                      'local_enroll_begin', 'user', setup['user_id'], 'success')
        def validate(q):
            actual = self.runtime.clock()
            if actual < now:
                raise ControlError('control_authority')
            live = self._valid_challenge(q, setup_id, token, 'setup', actual)
            if q.get('local_credentials', (live['user_id'],)) is not None:
                raise ControlError('control_authority')
            return live
        await self.reserve(audit, validate, row)
        await self._stage(challenge_id, content)
        user = await self.read(lambda q: q.get('users', (setup['user_id'],)))
        return dict(challenge=challenge_id + '.' + challenge_token, csrf=csrf, seed=seed,
                    uri=pyotp.TOTP(seed).provisioning_uri(user['email'], issuer_name='Hivemind'))

    @_bounded
    async def start(self, email, supplied_password, *, operation='signin', cookie=None, new_password=None):
        if operation not in ('signin', 'stepup', 'codes', 'password', 'replace'):
            raise ControlError('control_input')
        _password(supplied_password, minimum=0)
        if operation == 'password':
            _password(new_password)
        now, normalized = self.runtime.clock(), normalized_email(email)
        def find(q):
            # ADR-0038: two accounts that differ only by case sign in neither.
            try:
                found = select_email_row(q.scan('users'), normalized, email)
            except IdentityValidationError:
                found = None
            user = None if found is None else dict(found)
            cred = None if user is None else q.get('local_credentials', (user['user_id'],))
            return user, None if cred is None else dict(cred)
        user, cred = await self.read(find)
        try:
            valid = await asyncio.to_thread(self.hasher.verify, self.dummy if cred is None else cred['password_hash'], supplied_password)
        except VerificationError:
            valid = False
        now = self.runtime.clock()
        if user is None or cred is None or user['status'] != 'active':
            raise ControlError('control_authority')
        from .auth_policy import store_admit
        if operation != 'signin' and type(cookie) is not str:
            raise ControlError('control_authority')
        held_hash = None if operation == 'signin' else hashed(cookie)
        def held(q):
            if held_hash is None:
                return None
            actual = self.runtime.clock()
            if actual < now:
                raise ControlError('control_authority')
            identity = store_admit(q, 'session', held_hash, actual)
            session = q.resolve('session', held_hash)
            if identity.principal_id != user['user_id'] or operation == 'stepup' and session['auth_profile'] != 'local':
                raise ControlError('control_authority')
            return dict(session)
        if operation == 'signin':
            if cred['locked_until'] is not None and now < cred['locked_until']:
                raise ControlError('control_authority')
            if not valid:
                await self._failure(user['user_id'], cred, now)
                raise ControlError('control_authority')
        # #2468: only the holder of a live session of this user reaches its own budget, so an anonymous
        # caller can neither spend it nor be blocked by it; the anonymous lock does not apply here.
        parent = await self.read(held)
        if operation != 'signin':
            if self._held_locked(user['user_id'], now):
                raise ControlError('control_authority')
            if not valid:
                self._held_failure(user['user_id'], now)
                from .auth_native import _store_audit_refusal
                await _store_call(self.store, _store_audit_refusal, self.store, now, 'user', user['user_id'],
                                  'session', parent['session_id'], 'local_proof_failure', 'user', user['user_id'],
                                  ControlError('control_authority'))
                raise ControlError('control_authority')
        challenge_id, token, csrf = str(uuid4()), secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        next_hash = await asyncio.to_thread(self.hasher.hash, new_password) if operation == 'password' else None
        content = encode(dict(version=1, csrf_hash=hashed(csrf), held_hash=held_hash, new_password_hash=next_hash,
                              credential_fingerprint=_credential_fingerprint(cred)))
        digest = sha256(content).hexdigest()
        row = self._challenge(challenge_id, user['user_id'], operation, token, digest, now, WINDOW)
        audit = Audit(str(uuid4()), now, 'user', user['user_id'], 'local_credential', user['user_id'],
                      'local_signin_begin', 'user', user['user_id'], 'success')
        def validate(q):
            current_user, current = find(q)
            if current_user != user or current != cred or held(q) != parent:
                raise ControlError('control_authority')
            return current
        await self.reserve(audit, validate, row, attempts=16)
        await self._stage(challenge_id, content)
        return dict(challenge=challenge_id + '.' + token, csrf=csrf)

    def _locked(self, operation, user_id, credential, now):
        """The budget an operation answers to: its session holder's, or the anonymous lock (#2468)."""
        if operation in HELD_OPERATIONS:
            return self._held_locked(user_id, now)
        return credential['locked_until'] is not None and now < credential['locked_until']

    async def _failure(self, user_id, credential, now):
        audit = Audit(str(uuid4()), now, 'system', 'local-auth', 'local_credential', user_id,
                      'local_proof_failure', 'user', user_id, 'refused')
        def validate(q):
            row = q.get('local_credentials', (user_id,))
            if (row is None or any(row[key] != credential[key] for key in ('password_hash', 'totp_secret_enc', 'enrolled_at'))
                    or row['locked_until'] is not None and now < row['locked_until']):
                raise ControlError('control_authority')
            return dict(row)
        def update(q, row):
            attempts = (0 if row['locked_until'] is not None and now >= row['locked_until'] else row['failed_attempts']) + 1
            until = (utc(now) + timedelta(seconds=WINDOW)).strftime(STAMP) if attempts >= ATTEMPTS else None
            q.put('local_credentials', row | {'failed_attempts': attempts, 'locked_until': until})
        await self.command(audit, validate, update, attempts=16)

    @_bounded
    async def finish(self, challenge, csrf, code):
        user_id, result = await self._finish(challenge, csrf, code)
        # #2468: a committed proof clears the session holder's budget, as it clears the sign-in counter.
        self.held_failures.pop(user_id, None)
        return result

    async def _finish(self, challenge, csrf, code):
        identifier, token = _split(challenge)
        now = self.runtime.clock()
        if type(csrf) is not str or type(code) is not str:
            raise ControlError('control_input')
        def read(q):
            row = q.get('local_challenges', (identifier,))
            if row is None or row['operation'] not in ('enroll', 'signin', 'stepup', 'codes', 'password', 'replace'):
                raise ControlError('control_authority')
            row = self._valid_challenge(q, identifier, token, row['operation'], now)
            user = q.get('users', (row['user_id'],))
            cred = q.get('local_credentials', (row['user_id'],))
            if user is None or user['status'] not in ('active', 'pending'):
                raise ControlError('control_authority')
            return row, dict(user), None if cred is None else dict(cred)
        row, user, credential = await self.read(read)
        payload = await self._read_stage(row)
        now = self.runtime.clock()
        if not row['created_at'] <= now < row['expires_at']:
            raise ControlError('control_authority')
        if not hmac.compare_digest(payload.get('csrf_hash', ''), hashed(csrf)):
            raise ControlError('control_authority')
        if (row['operation'] != 'enroll' or payload.get('replacement_secret') is not None):
            if credential is None or not hmac.compare_digest(
                    payload.get('credential_fingerprint', ''), _credential_fingerprint(credential)):
                raise ControlError('control_authority')
        from .auth_policy import store_admit
        def validate(q):
            current = read(q)
            if current != (row, user, credential):
                raise ControlError('control_authority')
            actual = self.runtime.clock()
            if not now <= actual < row['expires_at']:
                raise ControlError('control_authority')
            if step is not None and _totp(seed, code, actual, last) != step:
                raise ControlError('control_authority')
            held_hash = payload.get('held_hash')
            if row['operation'] not in ('enroll', 'signin'):
                if type(held_hash) is not str:
                    raise ControlError('control_state')
                identity = store_admit(q, 'session', held_hash, actual)
                session = q.resolve('session', held_hash)
                if (identity.principal_id != row['user_id']
                        or row['operation'] == 'stepup' and session['auth_profile'] != 'local'):
                    raise ControlError('control_authority')
            if recovery and user['status'] == 'active' and not any(
                    q.scoped(t['tenant_id']).get('tenant_members', (t['tenant_id'], user['user_id'])) is not None
                    for t in q.scan('tenants')):
                raise TenantMembershipRequired()
            return current
        enrolling = row['operation'] == 'enroll'
        if enrolling:
            if (payload.get('replacement_secret') is None and credential is not None
                    or payload.get('replacement_secret') is not None and
                    (credential is None or credential['totp_secret_enc'] != payload['replacement_secret'])):
                raise ControlError('control_authority')
            seed, last = payload['seed'], -1
        else:
            if (credential is None or user['status'] != 'active'
                    or self._locked(row['operation'], user['user_id'], credential, now)):
                raise ControlError('control_authority')
            seed, last = self._unseal(user['user_id'], credential['totp_secret_enc']), credential['last_totp_step']
        step = _totp(seed, code, now, last)
        recovery_hash = hashed(code)
        recovery = (not enrolling and row['operation'] != 'stepup' and credential is not None
                    and recovery_hash in credential['recovery_codes_hash'].splitlines())
        if recovery or step is not None and row['operation'] == 'replace':
            next_id, next_token, next_csrf, next_seed = str(uuid4()), secrets.token_urlsafe(32), secrets.token_urlsafe(32), pyotp.random_base32()
            replacement_secret = self._seal(user['user_id'], pyotp.random_base32()) if recovery else credential['totp_secret_enc']
            replacement_credential = dict(credential)
            if recovery:
                replacement_credential['totp_secret_enc'] = replacement_secret
                replacement_credential['recovery_codes_hash'] = '\n'.join(
                    code_hash for code_hash in credential['recovery_codes_hash'].splitlines() if code_hash != recovery_hash)
            next_payload = dict(version=1, csrf_hash=hashed(next_csrf), seed=next_seed,
                password_hash=credential['password_hash'], replacement_secret=replacement_secret,
                credential_fingerprint=_credential_fingerprint(replacement_credential))
            content = encode(next_payload)
            digest = sha256(content).hexdigest()
            next_row = self._challenge(next_id, user['user_id'], 'enroll', next_token, digest, now, WINDOW)
            reserve_audit = Audit(str(uuid4()), now, 'user', user['user_id'], 'local_challenge', identifier,
                                  'local_challenge_reserve', 'user', user['user_id'], 'success')
            async def record_membership_refusal(error):
                from .auth_native import _store_audit_refusal
                await _store_call(self.store, _store_audit_refusal, self.store, self.runtime.clock(),
                    'user', user['user_id'], 'local_challenge', identifier,
                    'local_recovery', 'user', user['user_id'], error)
            try:
                await self.reserve(reserve_audit, validate, next_row)
            except TenantMembershipRequired as error:
                await record_membership_refusal(error)
                raise
            await self._stage(next_id, content)
            audit = Audit(str(uuid4()), now, 'user', user['user_id'], 'local_challenge', identifier,
                          'local_recovery' if recovery else 'local_replace_begin', 'user', user['user_id'], 'success')
            def replace(q, current):
                live_next = q.get('local_challenges', (next_id,))
                if live_next is None or dict(live_next) != next_row or self.runtime.clock() >= next_row['expires_at']:
                    raise ControlError('control_authority')
                if recovery:
                    codes = current[2]['recovery_codes_hash'].splitlines()
                    if recovery_hash not in codes:
                        raise ControlError('control_authority')
                    codes.remove(recovery_hash)
                    q.put('local_credentials', current[2] | {'totp_secret_enc': replacement_secret, 'last_totp_step': -1,
                        'recovery_codes_hash': '\n'.join(codes), 'failed_attempts': 0, 'locked_until': None})
                    _revoke_local_sessions(q, user['user_id'], now)
                else:
                    q.consume_totp_step(user['user_id'], step)
                q.put('local_challenges', current[0] | {'consumed_at': now})
            try:
                await self.command(audit, validate, replace)
            except TenantMembershipRequired as error:
                await record_membership_refusal(error)
                raise
            return user['user_id'], dict(challenge=next_id + '.' + next_token, csrf=next_csrf, seed=next_seed,
                        uri=pyotp.TOTP(next_seed).provisioning_uri(user['email'], issuer_name='Hivemind'))
        if step is None:
            audit = Audit(str(uuid4()), now, 'system', 'local-auth', 'local_challenge', identifier,
                          'local_factor_failure', 'user', user['user_id'], 'refused')
            def validate_failure(q):
                challenge_row, current_user, current_credential = read(q)
                original_row = {k: v for k, v in row.items() if k != 'failed_attempts'}
                live_row = {k: v for k, v in challenge_row.items() if k != 'failed_attempts'}
                original_credential = None if credential is None else {k: v for k, v in credential.items()
                    if k not in ('failed_attempts', 'locked_until')}
                live_credential = None if current_credential is None else {k: v for k, v in current_credential.items()
                    if k not in ('failed_attempts', 'locked_until')}
                actual = self.runtime.clock()
                if (live_row != original_row or current_user != user or live_credential != original_credential
                        or not now <= actual < row['expires_at']
                        or current_credential is not None
                           and self._locked(row['operation'], row['user_id'], current_credential, actual)
                        or _totp(seed, code, actual, last) is not None):
                    raise ControlError('control_authority')
                held_hash = payload.get('held_hash')
                if row['operation'] not in ('enroll', 'signin'):
                    identity = store_admit(q, 'session', held_hash, actual)
                    held = q.resolve('session', held_hash)
                    if (identity.principal_id != row['user_id']
                            or row['operation'] == 'stepup' and held['auth_profile'] != 'local'):
                        raise ControlError('control_authority')
                return challenge_row, current_user, current_credential
            def fail(q, current):
                challenge_row, _, current_credential = current
                q.put('local_challenges', challenge_row | {'failed_attempts': challenge_row['failed_attempts'] + 1})
                if current_credential is not None and row['operation'] not in HELD_OPERATIONS:
                    attempts = (0 if current_credential['locked_until'] is not None and now >= current_credential['locked_until']
                                else current_credential['failed_attempts']) + 1
                    until = (utc(now) + timedelta(seconds=WINDOW)).strftime(STAMP) if attempts >= ATTEMPTS else None
                    q.put('local_credentials', current_credential | {'failed_attempts': attempts, 'locked_until': until})
            await self.command(audit, validate_failure, fail, attempts=16)
            if row['operation'] in HELD_OPERATIONS:
                self._held_failure(row['user_id'], now)
            raise ControlError('control_authority')
        if row['operation'] == 'stepup':
            audit = Audit(str(uuid4()), now, 'user', user['user_id'], 'local_challenge', identifier,
                          'local_stepup', 'user', user['user_id'], 'success')
            def confirm(q, current):
                q.consume_totp_step(user['user_id'], step)
                current_credential = dict(q.get('local_credentials', (user['user_id'],)))
                q.put('local_credentials', current_credential | {'failed_attempts': 0, 'locked_until': None})
                q.put('local_challenges', current[0] | {'consumed_at': now})
            def current_session(q):
                identity = store_admit(q, 'session', payload['held_hash'], self.runtime.clock())
                session = q.resolve('session', payload['held_hash'])
                if identity.principal_id != user['user_id'] or session['auth_profile'] != 'local':
                    raise ControlError('control_authority')
                return session
            session = await self.read(current_session)
            from types import SimpleNamespace
            held = SimpleNamespace(user_id=user['user_id'], session_id=session['session_id'],
                                   local_credential_id=user['user_id'], expires_at_utc=session['expires_at'])
            try:
                self.runtime.step_ups.reserve(held, 'local', now, now)
            except ControlError as error:
                from .auth_native import _store_audit_refusal
                await _store_call(self.store, _store_audit_refusal, self.store, now, 'user', user['user_id'],
                    'local_challenge', identifier, 'local_stepup', 'user', user['user_id'], error)
                raise
            try:
                await self.command(audit, validate, confirm)
                session = await self.read(current_session)
                held = SimpleNamespace(user_id=user['user_id'], session_id=session['session_id'],
                                       local_credential_id=user['user_id'], expires_at_utc=session['expires_at'])
                confirmation = self.runtime.step_ups.record(held, 'local', now, now)
            finally:
                self.runtime.step_ups.release(held.session_id)
            return user['user_id'], dict(step_up='confirmed', confirmed_until_utc=confirmation.until_utc)
        cookie, next_csrf, session_id = secrets.token_urlsafe(32), secrets.token_urlsafe(32), str(uuid4())
        codes = [secrets.token_urlsafe(18) for _ in range(8)] if enrolling or row['operation'] == 'codes' else None
        encrypted_seed = self._seal(user['user_id'], seed) if enrolling else None
        end = (utc(now) + timedelta(seconds=self.runtime.browser_session_seconds)).strftime(STAMP)
        absolute = (utc(now) + timedelta(seconds=self.runtime.browser_session_absolute_seconds)).strftime(STAMP)
        end = min(end, absolute)
        personal_id = 'p_' + uuid4().hex
        action = ('local_replace' if enrolling and payload.get('replacement_secret') is not None else
                  'local_enroll' if enrolling else
                  'local_' + row['operation'] if row['operation'] in ('password', 'codes') else 'browser_login')
        audit = Audit(str(uuid4()), now, 'user', user['user_id'], 'local_challenge', identifier,
                      action, 'user', user['user_id'], 'success')
        def commit(q, current):
            live_row, live_user, live_credential = current
            memberships = [t for t in q.scan('tenants') if q.scoped(t['tenant_id']).get('tenant_members', (t['tenant_id'], user['user_id'])) is not None]
            if not memberships:
                if live_user['status'] != 'pending' or q.has_membership_history(user['user_id']):
                    raise TenantMembershipRequired()
                default = q.default_tenant_id
                tenant = None if default is None else q.get('tenants', (default,))
                if tenant is None or tenant['status'] != 'active':
                    raise ControlError('control_authority')
                q.scoped(default).put('tenant_members', dict(tenant_id=default, user_id=user['user_id'], role='member'))
                memberships.append(tenant)
            selected = memberships[0]['tenant_id'] if len(memberships) == 1 and memberships[0]['status'] == 'active' else None
            if enrolling:
                setup = q.get('local_challenges', (payload['setup_id'],)) if payload.get('replacement_secret') is None else None
                if payload.get('replacement_secret') is None and (setup is None or setup['operation'] != 'setup'
                        or setup['user_id'] != user['user_id'] or setup['consumed_at'] is not None or setup['revoked_at'] is not None
                        or not setup['created_at'] <= self.runtime.clock() < setup['expires_at'] or any(
                            item['user_id'] == user['user_id'] and item['operation'] == 'setup'
                            and item['created_at'] > setup['created_at'] for item in q.scan('local_challenges'))):
                    raise ControlError('control_authority')
                q.put('local_credentials', dict(user_id=user['user_id'], password_hash=payload['password_hash'],
                    totp_secret_enc=encrypted_seed, recovery_codes_hash='\n'.join(sorted(hashed(c) for c in codes)),
                    enrolled_at=now, last_totp_step=step, failed_attempts=0, locked_until=None))
                if setup is not None:
                    q.put('local_challenges', dict(setup) | {'consumed_at': now})
            else:
                q.consume_totp_step(user['user_id'], step)
                current_credential = dict(q.get('local_credentials', (user['user_id'],)))
                updates = {'failed_attempts': 0, 'locked_until': None}
                if row['operation'] == 'codes':
                    updates['recovery_codes_hash'] = '\n'.join(sorted(hashed(c) for c in codes))
                if row['operation'] == 'password':
                    updates['password_hash'] = payload['new_password_hash']
                q.put('local_credentials', current_credential | updates)
            if live_user['status'] == 'pending':
                q.put('users', live_user | {'status': 'active', 'updated_at': now})
            parent = None if payload.get('held_hash') is None else q.resolve('session', payload['held_hash'])
            if row['operation'] in ('password', 'codes') or enrolling and payload.get('replacement_secret') is not None:
                _revoke_local_sessions(q, user['user_id'], now)
            personal = [] if selected is None else [s for s in q.scoped(selected).scan('spaces') if s['kind'] == 'personal' and s['owner_user_id'] == user['user_id']]
            if not personal and selected is not None:
                q.scoped(selected).put('spaces', dict(space_id=personal_id, tenant_id=selected, owner_user_id=user['user_id'],
                    kind='personal', status='preparing', created_at=now, status_changed_at=now, retired_at=None))
            from .auth_browser import store_session_capacity
            store_session_capacity(q, user['user_id'], now, getattr(self.runtime, 'browser_sessions_per_user', 32),
                                   getattr(self.runtime, 'browser_sessions_total', 1024))
            scoped = q if selected is None else q.scoped(selected)
            session_end = end if parent is None else min(end, parent['expires_at'])
            session_absolute = absolute if parent is None else min(absolute, parent['original_not_after'])
            scoped.put('browser_sessions', dict(session_id=session_id, tenant_id=selected, user_id=user['user_id'],
                cookie_hash=hashed(cookie), csrf_hash=hashed(next_csrf), connection_id=None, subject=None, auth_profile='local',
                authentication_at=now, issued_at=now, expires_at=session_end, original_not_after=session_absolute, updated_at=now,
                revoked_at=None, parent_session_id=None))
            q.put('local_challenges', live_row | {'consumed_at': now})
            return session_end, selected is not None and (not personal or personal[0]['status'] == 'preparing')
        try:
            end, personal_prepare = await self.command(audit, validate, commit)
        except TenantMembershipRequired as error:
            from .auth_native import _store_audit_refusal
            await _store_call(self.store, _store_audit_refusal, self.store, self.runtime.clock(),
                audit.actor_kind, audit.actor_id, audit.credential_kind, audit.credential_id,
                audit.action, audit.target_kind, audit.target_id, error)
            raise
        return user['user_id'], dict(cookie=cookie, csrf=next_csrf, expires_at_utc=end, personal_prepare=personal_prepare,
                    **({'recovery_codes': codes} if codes is not None else {}))
