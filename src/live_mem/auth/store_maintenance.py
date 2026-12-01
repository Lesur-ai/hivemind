"""Store-backed Core maintenance endpoint; credentials never enter replies."""
import asyncio
import json
from hashlib import sha256
from uuid import uuid4

from starlette.responses import JSONResponse
from live_mem.core.auth_policy import RuntimeRefusal, store_internal_operator
from live_mem.core.store_maintenance import maintenance_status, pause_and_drain, resume_operation, settle_attempt, runtime_core_fence, require_refusal_fence
from hivemind_authority.snapshot_remote import _settle

async def _run(call, *args, **kwargs):
    return await _settle(asyncio.create_task(asyncio.to_thread(call, *args, **kwargs)))

class MaintenanceRouter:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope.get('path') != '/api/maintenance':
            return await self.app(scope, receive, send)
        async def reply(status, value):
            await JSONResponse(value, status_code=status)(scope, receive, send)
        if scope.get('method') != 'POST':
            return await reply(405, {'error': 'maintenance_input'})
        headers = [v for k, v in scope.get('headers', ()) if k.lower() == b'authorization']
        try:
            if len(headers) != 1 or not headers[0].startswith(b'Bearer ') or len(headers[0]) > 4103:
                raise ValueError
            secret = headers[0][7:].decode('utf-8')
            if not secret:
                raise ValueError
            from live_mem.core.auth_runtime import get_auth_runtime
            runtime = get_auth_runtime()
            if runtime is None or not getattr(runtime, '_store_only', False) or runtime.state != 'ready':
                return await reply(503, {'error': 'maintenance_unavailable'})
            store, at = runtime.authority, runtime.clock()
            fence = runtime_core_fence(runtime)
            await _run(runtime._core_lease.lease.check, *fence, at)
            digest = 'sha256:' + sha256(secret.encode()).hexdigest()
            identity = await _run(store.read, None, lambda q: store_internal_operator(q, digest, at))
            tenant_id = identity.tenant_id
        except (ValueError, UnicodeError, RuntimeRefusal):
            return await reply(401, {'error': 'maintenance_authority'})
        except Exception:
            return await reply(503, {'error': 'maintenance_unavailable'})
        body = bytearray()
        while True:
            message = await receive()
            if message['type'] != 'http.request':
                return
            body.extend(message.get('body', b''))
            if len(body) > 8192:
                return await reply(413, {'error': 'maintenance_input'})
            if not message.get('more_body'):
                break
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError
                result[key] = value
            return result
        try:
            at = runtime.clock()
            data = json.loads(body, object_pairs_hook=unique)
            if type(data) is not dict:
                raise ValueError
            action = data.get('action')
            fields = set(data)
            if action == 'status' and fields in ({'action'}, {'action', 'operation_id'}):
                result = await _run(maintenance_status, store, secret, tenant_id, at=at,
                                                 operation_id=data.get('operation_id'))
                # The startup witness result: why MID writes are refused, if they are.
                result['storage_qualification'] = ('qualified' if runtime.storage_delete_qualified
                                                   else runtime.storage_delete_reason)
            elif action == 'pause' and fields == {'action', 'operation_id', 'scopes', 'mode'}:
                result = await pause_and_drain(runtime, secret, tenant_id, data['scopes'],
                    operation_id=data['operation_id'], mode=data['mode'])
            elif action == 'resume' and fields == {'action', 'operation_id'}:
                await _run(resume_operation, store, secret, tenant_id, at=at,
                                        event_id=str(uuid4()), operation_id=data['operation_id'], core_fence=fence,
                                        clock=runtime.clock)
                summary = await _run(maintenance_status, store, secret, tenant_id, at=at)
                result = dict(status='ok', state=summary['state'], operation_id=data['operation_id'],
                              unknown=summary['unknown'], producer_coverage='declared')
            elif action == 'settle' and fields == {'action', 'event_id', 'outcome', 'reason'}:
                observed_sha256 = None
                if data['outcome'] in ('committed', 'refused'):
                    from uuid import UUID, uuid5
                    original = UUID(data['event_id'])
                    if str(original) != data['event_id']:
                        raise ValueError
                    def evidence_target(q):
                        row = (q.audit_event(str(uuid5(original, 'uncertain'))) or
                               q.audit_event(str(uuid5(original, 'attempted'))))
                        if row is not None and row['action'] in ('long.commit', 'backup.restore'):
                            if data['outcome'] != 'refused' or q.scoped(tenant_id).get('spaces', (row['target_id'],)) is None:
                                raise RuntimeRefusal('maintenance_conflict')
                            return None
                        if row is None or row['action'] not in ('short.write', 'mid.write'):
                            raise RuntimeRefusal('maintenance_conflict')
                        detail = json.loads(row['detail'])
                        if (detail.get('settles_event_id') != data['event_id']
                                or detail.get('object_key') != row['target_id']
                                or q.scoped(tenant_id).get('spaces', (detail.get('space_id'),)) is None):
                            raise RuntimeRefusal('maintenance_conflict')
                        if data['outcome'] == 'refused':
                            require_refusal_fence(q, tenant_id, detail['space_id'], data['event_id'], runtime.clock())
                        return row['target_id']
                    target = await _run(store.read, None, evidence_target)
                    observed = await runtime.storage.read_exact_bytes(target, max_bytes=1024 * 1024) if target is not None else None
                    if observed is not None:
                        observed_sha256 = sha256(observed).hexdigest()
                await _run(settle_attempt, store, secret, tenant_id, data['event_id'],
                           data['outcome'], data['reason'], at=at, event_id=str(uuid4()), observed_sha256=observed_sha256, core_fence=fence)
                result = dict(status='ok', event_id=data['event_id'], outcome=data['outcome'])
            else:
                raise ValueError
            result['authority'] = 'store'
            if 'store_version' not in result:
                result['store_version'] = store.store_version

        except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
            return await reply(400, {'error': 'maintenance_input'})
        except RuntimeRefusal as exc:
            code = str(exc)
            if code not in ('maintenance_input', 'maintenance_conflict', 'maintenance_foreign_operation', 'maintenance_unsettled', 'settle_too_early', 'maintenance_proof_required'):
                code = 'maintenance_conflict'
            return await reply(409, {'error': code})
        except Exception:
            return await reply(503, {'error': 'maintenance_unavailable'})
        return await reply(200, result)
