"""One source-bound automatic service journey; model output is synthetic.

Reuses the existing native installer/issuance, HTTP inference emulator and MCP
SDK. No production operation is patched. Neo4j/Qdrant are isolated prerequisites;
SQLite objects/authority and all application processes belong to this test.
"""
import asyncio
import base64
from collections import Counter
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import time
from uuid import uuid4

from tests.fakes.inference_emulator import InferenceEmulator, openai_chat_payload, openai_embeddings_payload
from tests.fakes.inference_fakes import temporal_unknown_payload

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / 'tests/fixtures/memory-lifecycle-1913.json'


def synthetic_completion(record, counts):
    """Script the existing HTTP emulator, never the production consumer."""
    if record['url'].endswith('/embeddings'):
        request = record['json']
        assert request.get('encoding_format', 'float') == 'float'
        inputs = request['input']
        inputs = inputs if isinstance(inputs, list) else [inputs]
        payload = openai_embeddings_payload(len(inputs))
        # Controlled relevance, not model semantics: unlike equal canned
        # vectors this permits the real bounded search to find source facts.
        for row, text in zip(payload['data'], inputs, strict=True):
            row['embedding'] = [1., 0., 0., 0.] if 'backup' in text.lower() and 'version' in text.lower() else [0., 1., 0., 0.]
        counts['embedding'] += 1
        return {'body': payload}
    if not record['url'].endswith('/chat/completions'):
        return None  # Existing emulator owns model discovery.
    request = record['json']
    messages = request['messages']
    user = messages[-1]['content']
    if '=== LIVE NOTES TO INTEGRATE' in user:
        counts['consolidation'] += 1
        section = user.split('=== LIVE NOTES TO INTEGRATE', 1)[1].split('=== CURRENT BANK FILES ===', 1)[0]
        # #3281: each note sits between server-written fence lines.
        notes = [(index, body) for _, index, body in re.findall(
            r'<<([0-9a-f]+) Note ([0-9]+)/[0-9]+ \[[^\n]+\]>>\n(.*?)\n<<\1 end Note \2/[0-9]+>>', section, re.S)]
        assert len(notes) == 2, 'This fixture requires actual two-note batches'
        payload = {'file_edits': [{'filename': 'facts.md', 'action': 'edit', 'operations': [{
            'type': 'append_to_section', 'heading': '## Status',
            'content': '\n\n'.join(text.strip() for _, text in notes),
            'reason': 'Integrate the synthetic input observations.',
            'notes': [int(index) for index, _ in notes]}]}],
            'discarded_notes': [], 'synthesis': 'Synthetic observations integrated with their sources.'}
        text = json.dumps(payload)
    else:
        try:
            packet = json.loads(messages[1]['content'])
        except (ValueError, IndexError):
            packet = None
        if isinstance(packet, dict) and 'schema' in packet:
            data = packet['data']
            if 'candidate_assertions' in data:
                phase = 'd2' if 'existing_ontology' in data else 'd1'
                counts[phase] += 1
                payload = {'entity_types': [{'name': 'Device', 'description': 'An identified operational system.'}],
                           'relation_types': [{'name': 'USES', 'description': 'Subject uses object.'}]}
                if phase == 'd2':
                    payload['mode'] = 'complete'
            else:
                counts['open_extract'] += 1
                payload = {'assertions': [{'subject': 'Beacon', 'predicate': 'uses', 'object': 'backup 7.42.0',
                    'polarity': 'affirmed', 'condition': None, 'evidence': [{'passage_id': passage['passage_id']}]
                    } for passage in data['passages']]}
            text = json.dumps(payload)
        elif 'structured information extraction' in messages[0]['content']:
            counts['document_extract'] += 1
            # #2881: the strict graph schema requires every key, description included.
            payload = {'entities': [{'name': 'Beacon', 'type': 'Device', 'description': None},
                {'name': 'Backup 7.42.0', 'type': 'Device', 'description': None}],
                'relations': [{'from_entity': 'Beacon', 'to_entity': 'Backup 7.42.0', 'type': 'USES',
                               'description': None}],
                'summary': 'Beacon uses backup 7.42.0.', 'key_topics': ['Backup']}
            if 'TEMPORAL_SOURCE_JSON\n' in messages[1]['content']:
                payload = temporal_unknown_payload(payload, messages[1]['content'])
            text = json.dumps(payload)
        else:
            assert messages[0]['content'].startswith(('Produce selective MEDIUM-TERM memory', 'Distill reusable lessons'))
            counts['compaction'] += 1
            text = ('# Facts\n\n## Status\n\nBeacon uses backup version 7.42.0, effective 2026-10-01. '
                    'The synthetic project verifies restoration checksums and retains dated operational evidence.')
            if 'nine recovery attempts' in user:
                text += ' Since 2026-11-01 it permits nine recovery attempts; six was the earlier limit.'
            # #2881: text generation answers in the provider text envelope.
            text = json.dumps({'text': text})
    return {'body': openai_chat_payload(text, model='emulated-chat-model')}


def fixture_install(directory, corpus, secret):
    from live_mem.auth_install_cli import install
    from live_mem.core.auth_browser import hashed
    from live_mem.core.auth_native import store_owned_agent, store_issue_credential
    from live_mem.core.auth_automation import store_configure
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    from hivemind_storage.sqlite import SQLiteObjectStore
    authority = directory / 'authority'
    authority.mkdir(mode=0o700)
    path = authority / 'authority.sqlite'
    ids = install(path, 'nightly@example.org', SQLiteAuthority, internal_secret=secret)
    deployment, tenant, owner = (ids[key] for key in ('deployment_id', 'tenant_id', 'owner_id'))
    store = SQLiteAuthority(path, deployment)
    now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    session = str(uuid4())
    def seed(tx):
        user = dict(tx.get('users', (owner,)))
        tx.put('users', user | {'status': 'active', 'updated_at': now})
        q = tx.scoped(tenant)
        q.put('spaces', dict(space_id=corpus['space'], tenant_id=tenant, owner_user_id=None, kind='common',
            created_at=now, status_changed_at=now, retired_at=None, status='active'))
        q.put('grants', dict(grant_id=str(uuid4()), tenant_id=tenant, subject_kind='user', subject_id=owner,
            scope_kind='space', scope_id=corpus['space'], level='manage', created_by=owner, revoked_at=None))
        q.put('browser_sessions', dict(session_id=session, tenant_id=tenant, user_id=owner,
            cookie_hash=hashed('synthetic-cookie'), csrf_hash=hashed('synthetic-csrf'), auth_profile='local',
            connection_id=None, subject=None, authentication_at=now, issued_at=now, expires_at=expiry,
            original_not_after=expiry, updated_at=now, revoked_at=None, parent_session_id=None))
    store.transact(None, store.store_version, Audit(str(uuid4()), now, 'system', deployment, 'system', deployment,
        'fixture', 'deployment', deployment, 'success'), seed)
    credentials = []
    for index in range(2):
        agent = str(uuid4())
        store_owned_agent(store, 'synthetic-cookie', 'synthetic-csrf', now, str(uuid4()), agent,
            f'nightly-author-{index}', ({'resource_kind': 'space', 'resource_id': corpus['space'], 'actions': ['read', 'write']},))
        credential = store_issue_credential(store, 'synthetic-cookie', 'synthetic-csrf', now, str(uuid4()), agent, str(uuid4()), expiry)
        credentials.append({'agent_id': agent, 'secret': credential['secret']})
    store_configure(store, dict(mode='browser', tenant_id=tenant, user_id=owner, session_id=session),
                    corpus['space'], now, 6, now)
    assert store.verify_audit()
    store.close()
    objects = SQLiteObjectStore(directory / 'objects.sqlite', deployment_id=deployment, create=True, exclusive_create=True)
    for name, content in {'_meta.json': json.dumps({'space_id': corpus['space'], 'created_at': now}),
                          '_rules.md': corpus['rules'], 'bank/facts.md': corpus['initial_bank']}.items():
        objects.put(corpus['space'] + '/' + name, content.encode(), content_type='text/markdown', absent=True)
    objects.close()
    graph_deployment = str(uuid4())
    SQLiteObjectStore(directory / 'graph.sqlite', deployment_id=graph_deployment, create=True, exclusive_create=True).close()
    return ids, credentials, graph_deployment


async def automatic_service_journey(directory):
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from hivemind_authority.sqlite import SQLiteAuthority
    from hivemind_storage.sqlite import SQLiteObjectStore
    corpus = json.loads(CORPUS.read_text())
    assert corpus['version'] == 1 and corpus['expected_fact'] not in corpus['query']
    source_sha, source_clean = None, False  # Uncommitted local diagnostics cannot qualify CI.
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        source_sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        source_clean = subprocess.run(['git', 'diff', '--quiet', 'HEAD'], cwd=ROOT).returncode == 0
        assert source_clean and source_sha == os.environ['GITHUB_SHA'], 'CI must execute the committed source'
    directory.chmod(0o700)  # Clear inherited setgid on this test-owned private root.
    # The explicit service job must supply both actual isolated datastores.
    neo4j, password, qdrant = (os.environ[key] for key in ('HM_MEMORY_NEO4J_URI', 'HM_MEMORY_NEO4J_PASSWORD', 'HM_MEMORY_QDRANT_URL'))
    secret = 'synthetic-nightly-internal-' + uuid4().hex
    ids, credentials, graph_deployment = fixture_install(directory, corpus, secret)
    ports = []
    while len(ports) < 3:
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
            if port not in ports:
                ports.append(port)
    core_port, graph_port, machine_port = ports
    counts, processes, handles = Counter(), [], []
    started = time.monotonic()
    async with InferenceEmulator(scripted=lambda request: synthetic_completion(request, counts),
                                 embedding_dimensions=4) as provider:
        env = {key: os.environ[key] for key in ('PATH', 'LANG', 'TMPDIR') if key in os.environ}
        python_paths = [str(ROOT / 'src'), str(ROOT / 'services/graph-memory/src')]
        if os.environ.get('PYTHONPATH'):
            python_paths.append(os.environ['PYTHONPATH'])
        env.update(PYTHONPATH=os.pathsep.join(python_paths),
            PYTHONDONTWRITEBYTECODE='1', HIVEMIND_AUTH='on', HIVEMIND_MESH_ENABLED='false',
            ADMIN_BOOTSTRAP_KEY='synthetic-bootstrap-' + uuid4().hex,
            STORAGE_BACKEND='sqlite', SQLITE_PATH=str(directory / 'objects.sqlite'), SQLITE_DEPLOYMENT_ID=ids['deployment_id'],
            AUTHORITY_BACKEND='sqlite', AUTHORITY_STORE_PATH=str(directory / 'authority/authority.sqlite'),
            AUTHORITY_IMAGE_DIGEST='sha256:' + 'a' * 64,  # Explicit synthetic fixture identity, no image qualification claim.
            OPERATIONAL_DIRECTORY=str(directory / 'operational'),
            MCP_SERVER_HOST='127.0.0.1', MCP_SERVER_PORT=str(core_port), HIVEMIND_INTERNAL_PORT=str(machine_port),
            LONG_EMBEDDED_URL=f'http://127.0.0.1:{graph_port}', LONG_EMBEDDED_TOKEN=secret,
            LONG_EMBEDDED_TOKEN_FILE=str(directory / 'embedded-token'), AUTH_BROWSER_TRUSTED_PROXIES='["127.0.0.1/32"]',
            AUTO_CONSOLIDATION_THRESHOLD='6', CONSOLIDATION_BATCH_SIZE='2', CONSOLIDATION_COOLDOWN_SECONDS='0',
            BANK_FILE_MAX_SIZE='1000', MID_AUTO_COMPACT='true', MID_AUTO_ARCHIVE='true')
        # Store-native Core admits and serves work. The worker and Graph own
        # inference here, so Core's unrelated timed health probes do not make
        # the journey's provider budget depend on the runner's wall clock.
        inference = dict(INFERENCE_CHAT_PROVIDER='openai-compatible', INFERENCE_CHAT_API_URL=provider.v1_url,
            INFERENCE_CHAT_API_KEY='synthetic-only', INFERENCE_CHAT_MODEL='emulated-chat-model',
            INFERENCE_CHAT_CONTEXT_WINDOW='131072', INFERENCE_CHAT_MAX_OUTPUT_TOKENS='16384',
            INFERENCE_EMBEDDING_PROVIDER='openai-compatible', INFERENCE_EMBEDDING_API_URL=provider.v1_url,
            INFERENCE_EMBEDDING_API_KEY='synthetic-only', INFERENCE_EMBEDDING_MODEL='emulated-embedding-model',
            INFERENCE_EMBEDDING_DIMENSIONS='4', INFERENCE_EMBEDDING_MAX_INPUT_BYTES='262144')
        (directory / 'operational').mkdir(mode=0o700)
        async def start(label, arguments, settings):
            log = (directory / (label + '.log')).open('wb')
            handles.append(log)
            process = await asyncio.create_subprocess_exec(sys.executable, *arguments, cwd=directory, env=settings,
                stdout=log, stderr=subprocess.STDOUT)
            processes.append(process)
            return process
        async def ready(url):
            async with httpx2.AsyncClient(trust_env=False, timeout=2) as client:
                async with asyncio.timeout(45):
                    while True:
                        assert all(p.returncode in (None, 0) for p in processes), 'Inspect owned process logs'
                        try:
                            if (await client.get(url)).status_code == 200:
                                return
                        except httpx2.HTTPError:
                            pass
                        await asyncio.sleep(.1)
        try:
            init = await start('operational-init', ['-m', 'live_mem.core.operational', '--initialize'], env)
            assert await init.wait() == 0, 'operational fixture initialization failed'
            await start('core', ['-m', 'live_mem'], env)
            await ready(f'http://127.0.0.1:{core_port}/health')
            graph_env = env | inference | dict(ADMIN_BOOTSTRAP_KEY='', GRAPH_STORAGE_BACKEND='sqlite', GRAPH_SQLITE_PATH=str(directory / 'graph.sqlite'),
                GRAPH_SQLITE_DEPLOYMENT_ID=graph_deployment, HIVEMIND_CORE_INTERNAL_URL=f'http://127.0.0.1:{machine_port}',
                HIVEMIND_AUTH_CORE_URL=f'http://127.0.0.1:{core_port}', HIVEMIND_AUTH_DEPLOYMENT_ID=ids['deployment_id'],
                HIVEMIND_AUTH_TRANSPORT_TOKEN=secret, NEO4J_URI=neo4j, NEO4J_PASSWORD=password, QDRANT_URL=qdrant)
            await start('graph', ['-m', 'mcp_memory.server', '--host', '127.0.0.1', '--port', str(graph_port)], graph_env)
            await ready(f'http://127.0.0.1:{graph_port}/ready')
            await start('worker', ['-m', 'live_mem.worker'], env | inference)
            async def with_session(credential, action):
                async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + credential['secret'],
                        'X-Forwarded-Proto': 'https'}, trust_env=False, timeout=90) as client:
                    async with streamable_http_client(f'http://127.0.0.1:{core_port}/mcp', http_client=client) as (read, write):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            async def call(name, arguments):
                                result = await session.call_tool(name, {'space_id': corpus['space']} | arguments)
                                value = json.loads(result.content[0].text)
                                assert not result.is_error and value.get('status') not in ('error', 'access_denied'), (name, value)
                                return value
                            return await action(call)
            notes, frozen, catalogue_calls, cycles = [], None, None, []
            for cycle_index, texts in enumerate(corpus['cycles']):
                for index, text in enumerate(texts):
                    async def admit(call):
                        return await call('short_note', {'category': 'observation',
                            'content': text + '\n\n' + corpus['padding'] * corpus['padding_repetitions']})
                    result = await with_session(credentials[index % 2], admit)
                    assert result['status'] == 'created', result
                    notes.append(result['filename'])
                async def settled(call):
                    deadline, documents = time.monotonic() + 180, {}
                    while time.monotonic() < deadline:
                        state = await call('space_info', {})
                        result = state.get('automatic_consolidation', {}).get('last_result')
                        if result and result.get('status') == 'ok' and state.get('live', {}).get('notes_count') == 0:
                            # The public passive status exposes bootstrap and the
                            # capture backlog; do not read a half-created destination.
                            status = await call('graph_status', {'archive': True})
                            projection = status['mid_archive_projection']
                            assert projection['readable'] and not projection['error'], projection
                            if (status.get('reachable') is True and projection['pending'] == 0
                                    and status.get('graph_stats', {}).get('document_count') == cycle_index + 1):
                                documents = await call('long_document_list', {'limit': 100, 'origin': 'mid_archive'})
                                assert len(documents['documents']) == cycle_index + 1
                                return state, documents
                        await asyncio.sleep(.5)
                    raise AssertionError({'automatic': state.get('automatic_consolidation'),
                        'remaining_notes': state.get('live'), 'documents': documents})
                state, documents = await with_session(credentials[0], settled)
                async def catalogue(call):
                    return await call('ontology_get', {'scope': 'mid_archive'})
                ontology = await with_session(credentials[0], catalogue)
                assert ontology['kind'] == 'automatic' and ontology['frozen'] is True
                if frozen is None:
                    frozen = ontology['content']
                    catalogue_calls = counts['d1'], counts['d2']
                assert ontology['content'] == frozen, 'Second cycle must reuse the frozen catalogue'
                assert (counts['d1'], counts['d2']) == catalogue_calls, 'A frozen catalogue must not be crafted again'
                cycles.append({'cycle': cycle_index + 1, 'documents': len(documents['documents']), 'ontology': ontology['name']})
            async def verify(call):
                history = await call('journal_query', {'limit': 100})
                entries = history['entries']
                assert len(entries) == 6 and all(e['application_status'] == 'applied' for e in entries), history
                observed = [note for entry in entries for note in entry['notes']]
                assert len(observed) == 12 and all(n['status'] == 'integrated' for n in observed)
                assert {n['agent'] for n in observed} == {'nightly-author-0', 'nightly-author-1'}
                documents = await call('long_document_list', {'limit': 100, 'origin': 'mid_archive'})
                objects = SQLiteObjectStore(directory / 'objects.sqlite', deployment_id=ids['deployment_id'])
                try:
                    inventory, more = objects.inventory_page('_backups/' + corpus['space'] + '/', limit=1000)
                    assert not more
                    sources = {row.digest: objects.get(row.key).content for row in inventory if row.key.endswith('/bank/facts.md')}
                    assert len(sources) == 2 and all(len(raw) > 65536 for raw in sources.values())
                    for doc in documents['documents']:
                        result = await call('long_document_get', {'document_id': doc['document_id'], 'include_content': True, 'content_format': 'raw'})
                        raw = base64.b64decode(result['content_base64'], validate=True)
                        assert sources[hashlib.sha256(raw).hexdigest()] == raw, 'Complete archive bytes must match the retained preimage'
                finally:
                    objects.close()
                result = await call('long_query', {'query': corpus['query'], 'limit': 5})
                assert result.get('rag_chunks') and corpus['expected_fact'] in json.dumps(result['rag_chunks']), result
                document_ids = {doc['document_id'] for doc in documents['documents']}
                assert any(chunk.get('doc_id') in document_ids and corpus['expected_fact'] in chunk.get('text', '')
                           for chunk in result['rag_chunks']), 'The retrieved fact must name its verified archived document'
                return len(entries)
            batches = await with_session(credentials[0], verify)
            store = SQLiteAuthority(directory / 'authority/authority.sqlite', ids['deployment_id'])
            try:
                assert store.verify_audit()
            finally:
                store.close()
            assert counts['consolidation'] == batches == 6 and counts['compaction'] == 2, counts
            # This capture has one input file in D1, no further D2 documents.
            assert counts['d1'] == 1 and counts['document_extract'] > 0, counts
            requests_by_path = Counter(urlsplit(request['url']).path for request in provider.requests)
            assert len(provider.requests) <= 64, dict(requests_by_path)
            proof = dict(status='passed', source_sha=source_sha, source_clean=source_clean,
                run_id=os.environ.get('GITHUB_RUN_ID'), run_attempt=int(os.environ.get('GITHUB_RUN_ATTEMPT', '0')),
                runtime=dict(implementation=sys.implementation.name, python=list(sys.version_info[:3]),
                             machine='x64' if platform.machine() in ('x86_64', 'AMD64') else platform.machine()),
                corpus_sha256=hashlib.sha256(CORPUS.read_bytes()).hexdigest(),
                cycles=cycles, notes=12, batches=batches, counters=dict(counts), provider_requests=len(provider.requests),
                request_body_bytes=sum(len(r['body']) for r in provider.requests), elapsed_seconds=round(time.monotonic() - started, 3),
                components='actual Core/worker/Graph processes, SQLite authority/objects, Neo4j, Qdrant, native MCP and HTTP inference adapter',
                synthetic='provider responses/embeddings and fixture install/consent; no paid-model semantic or image qualification claim')
            (directory / 'memory-proof.json').write_text(json.dumps(proof, indent=2))
            return proof
        finally:
            for process in reversed(processes):
                if process.returncode is None:
                    process.terminate()
            for process in reversed(processes):
                if process.returncode is None:
                    try:
                        await asyncio.wait_for(process.wait(), 10)
                    except TimeoutError:
                        process.kill()
                        await process.wait()
            for handle in handles:
                handle.close()
