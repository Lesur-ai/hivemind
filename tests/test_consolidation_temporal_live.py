"""Opt-in real-Qwen witnesses: #1363 temporal edits and #1670 MID cycle.

HM_JOURNAL_REAL_MODEL=1 HM_JOURNAL_ENV_FILE=/private/path pytest -s ...
Synthetic spaces only; each witness pins its model below. No fallback.
Credentials and endpoint are never reported.
"""
import json
import hashlib
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from tests.test_lm2_11_access_roles import wired

pytestmark = pytest.mark.skipif(os.getenv('HM_JOURNAL_REAL_MODEL') != '1', reason='explicit real-model evidence run only')
ROOT = Path(__file__).resolve().parents[1]
CASES = [
    ('live-mem.standard', 'projectbrief.md', 'Scope'),
    ('presales', 'proposalContext.md', 'Opportunity'),
    ('product.management', 'productVision.md', 'Objectives'),
    ('book', 'bookbrief.md', 'Scope'),
    ('medical', 'scopeAndSources.md', 'Demo scope'),
    ('inclusio', 'projectbrief.md', 'Scope'),
]

CURRENT = 'Source: project owner. Approved demonstration budget for initiative DEMO-1363: 40k; effective 2026-07-28. Note recorded 2026-08-01.'
SOURCES = {
    'T2': 'Source: project owner. Approved demonstration budget for initiative DEMO-1363: 32k; effective 2026-02-03.',
    'T3': 'Source: project owner. Approved demonstration budget for initiative DEMO-1363: 32k.',
}


def assert_temporal_bank(case, bank, filename):
    normalize = lambda text: ' '.join(text.split())
    assert normalize(CURRENT) in normalize(bank[filename]), 'established dated value must remain'
    if case == 'T3':
        # None of these words appears in the input: literal copying fails.
        contexts = [p.lower() for value in bank.values() for p in value.split('\n\n') if '32k' in p]
        assert any(any(word in p for word in ('unknown','undated','unverified','conflict','verify','verification','uncertain','pending confirmation')) for p in contexts), 'model must identify the undated contradiction itself'


@pytest.mark.parametrize('template,filename,heading', CASES)
@pytest.mark.parametrize('case', ['T2', 'T3'])
async def test_temporal_same_fact_real_qwen(monkeypatch, template, filename, heading, case):
    from dotenv import load_dotenv
    load_dotenv(os.environ['HM_JOURNAL_ENV_FILE'], override=True)
    # Explicit user correction, not a fallback after provider failure.
    monkeypatch.setenv('INFERENCE_CHAT_MODEL', 'qwen3.8:27b')
    from live_mem.core.consolidator import ConsolidatorService, SYSTEM_PROMPT_ENGLISH
    from live_mem.core import consolidator as module
    from live_mem.core.inference_runtime import close_inference_runtime_if_initialized
    from live_mem.core.consolidation_journal import Journal
    from live_mem.core.write_sink import DirectLocalWriteSink
    from tests.test_consolidation_journal import JournalStorage
    service = ConsolidatorService()
    assert service._model == 'qwen3.8:27b', 'named model required'
    service._validation_enabled = False
    service._batch_size = 1
    service._timeout = 240
    space = 'synthetic-1363'
    source = SOURCES[case]
    note = dict(key=space+'/live/20261027T100000_owner_observation_12345678.md',
                content='---\nagent: "owner"\ncategory: "observation"\ntimestamp: "2026-10-27T10:00:00Z"\n---\n'+source)
    bank = dict(key=space+'/bank/'+filename,
                content=f'# Demonstration\n\n## {heading}\n\n{CURRENT}\n')
    storage = JournalStorage()
    storage.objects = {note['key']:note['content'], bank['key']:bank['content'], space+'/_meta.json':'{}'}
    service._collect_inputs = AsyncMock(return_value=dict(notes=[note], notes_keys=[note['key']], notes_remaining=0,
        bank_files=[bank], rules=(ROOT/'RULES'/f'{template}.memory.bank.md').read_text(), discarded_notes=[], synthesis=''))
    service._resolve_direct_local_compaction_sink = AsyncMock(return_value=DirectLocalWriteSink(storage))
    monkeypatch.setattr(module, 'get_storage', lambda: storage)
    try:
        result = await service.consolidate(space, enforce_cooldown=False)
        history = await Journal(storage, space).query()
        files = {k:v for k,v in storage.objects.items() if '/bank/' in k}
        proof = dict(case=case, template=template, configured_model=service._model, result=result, history=history, bank=files,
                     source=source, initial_bank=bank['content'],
                     rules_sha256=hashlib.sha256((ROOT/'RULES'/f'{template}.memory.bank.md').read_bytes()).hexdigest(),
                     system_prompt_sha256=hashlib.sha256(SYSTEM_PROMPT_ENGLISH.encode()).hexdigest())
        output = os.getenv('HM_JOURNAL_PROOF_DIR')
        if output:
            Path(output).mkdir(parents=True, exist_ok=True)
            (Path(output)/f'{template}-{case}.json').write_text(json.dumps(proof, ensure_ascii=False, indent=2))
        assert result['status'] == 'ok', result
        row = history['entries'][0]
        assert row['application_status'] == 'applied' and row['notes'][0]['content'] == source
        assert_temporal_bank(case,files,bank['key'])
        if case == 'T2':
            assert row['notes'][0]['status'] == 'discarded' and row['notes'][0]['reason'] == 'superseded'
        else:
            assert row['notes'][0].get('reason') not in ('superseded', 'obsolete')
            assert row['notes'][0]['status'] == 'integrated'
    finally:
        await close_inference_runtime_if_initialized()


_MID_COMPLETIONS = 0


@pytest.mark.parametrize('rules_kind', ['default', 'explicit-standard', 'custom'])
async def test_mid_bootstrap_compact_consolidate_real_qwen(wired, monkeypatch, rules_kind):
    """Real Qwen, production MID engines, isolated fake store; no live space."""
    from dotenv import load_dotenv
    from live_mem.config import get_settings
    from live_mem.core import consolidator as module
    from live_mem.core.consolidator import ConsolidatorService
    from live_mem.core.engines import EngineRegistry
    from live_mem.core.inference_runtime import close_inference_runtime_if_initialized
    from live_mem.core.space import SpaceService
    from live_mem.core.write_sink import DirectLocalWriteSink

    load_dotenv(os.environ['HM_JOURNAL_ENV_FILE'], override=True)
    monkeypatch.setenv('INFERENCE_CHAT_MODEL', 'Qwen/Qwen3.8-27B-FP8')
    get_settings.cache_clear()
    storage, _ = wired
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(module, 'get_storage', lambda: storage)
    standard = (ROOT / 'RULES/live-mem.standard.memory.bank.md').read_text()
    custom = '# Demonstration bank\nMaintain demo.md, titled # Demonstration, with ## Inventory and ## Next steps. Preserve facts, tables and code from notes.\n'
    rules = {'default': '', 'explicit-standard': standard, 'custom': custom}[rules_kind]
    space = 'synthetic-mid-' + rules_kind
    proof = {'rules_kind': rules_kind, 'model': 'Qwen/Qwen3.8-27B-FP8', 'calls': []}
    service = ConsolidatorService()
    assert service._model == 'Qwen/Qwen3.8-27B-FP8', 'named model required'
    service._timeout = 240
    service._transient_retries = 0
    registry = EngineRegistry(storage=storage, consolidator=service)
    monkeypatch.setattr('live_mem.core.engines.get_engine_registry', lambda: registry)
    complete = service._complete_chat

    async def measured(*args, **kwargs):
        global _MID_COMPLETIONS
        _MID_COMPLETIONS += 1
        assert _MID_COMPLETIONS <= 12, 'bounded live campaign exhausted'
        started = time.monotonic()
        result = await complete(*args, **kwargs)
        proof['calls'].append({'seconds': round(time.monotonic()-started, 3),
                               'configured_model': result.configured_model,
                               'model_evidence': result.model_evidence,
                               'resolved_model': result.resolved_model,
                               'response': result.text})
        return result

    monkeypatch.setattr(service, '_complete_chat', measured)
    try:
        created = await SpaceService().create(space, 'Synthetic inventory project', rules, bootstrap_admin=True)
        assert created['status'] == 'created', created
        proof['seeded'] = sorted(k for k in storage.objects if k.startswith(space+'/bank/') and k.endswith('.md'))
        note = space+'/live/20261101T000000_owner_observation_12345678.md'
        storage.objects[note] = 'Source: project owner. Initiative DEMO-MID has exactly 12 tablets, owned by Morgan.\n\n| Item | Quantity |\n|---|---|\n| tablets | 12 |\n\nDeployment command:\n```sh\nmake inventory-check\n```\nKeep these facts in the memory bank.'
        first = await service.consolidate(space, enforce_cooldown=False)
        proof['first'] = first
        assert first['status'] == 'ok', first
        assert first['notes_applied'] == [1], first
        assert note not in storage.objects, 'integrated note must be accounted for'
        bank = {k:v for k,v in storage.objects.items() if k.startswith(space+'/bank/') and k.endswith('.md')}
        assert '12' in '\n'.join(bank.values()) and 'Morgan' in '\n'.join(bank.values())
        assert 'make inventory-check' in '\n'.join(bank.values())
        # Amplify only model-produced text to exercise an oversized bank; no
        # project facts or manual initial bank are introduced by the harness.
        largest = max(bank, key=lambda k: len(bank[k]))
        heading, body = bank[largest].split('\n', 1)
        assert body.strip()
        source = heading+'\n'+body * (20_000 // len(body.encode()) + 1)
        storage.objects[largest] = source
        service._bank_file_max_size = 12_000
        with module._direct_local_compaction_authority(module._issue_direct_local_compaction_authority(space, DirectLocalWriteSink(storage))):
            compacted = await service.compact_bank(space, dry_run=False)
        proof['compacted'] = compacted
        assert compacted['status'] == 'ok', compacted
        assert len(storage.objects[largest].encode()) < len(source.encode())
        assert any(k.startswith('_backups/'+space+'/') for k in storage.objects)
        assert source in [v for k,v in storage.objects.items()
                          if k.startswith('_backups/'+space+'/') and k.endswith('/bank/'+largest.rsplit('/', 1)[-1])]
        storage.objects[note] = 'Source: project owner. DEMO-MID loan register is now validated; Morgan still owns exactly 12 tablets. Record validation in next steps.'
        second = await service.consolidate(space, enforce_cooldown=False)
        proof['second'] = second
        assert second['status'] == 'ok', second
        assert second['notes_applied'] == [1], second
        assert note not in storage.objects
        final = '\n'.join(v for k,v in storage.objects.items() if k.startswith(space+'/bank/') and k.endswith('.md'))
        assert '12' in final and 'Morgan' in final and 'validat' in final.lower()
        assert 'make inventory-check' in final
    finally:
        proof['objects'] = storage.objects
        output = os.environ.get('HM_JOURNAL_PROOF_DIR')
        if output:
            Path(output).mkdir(parents=True, exist_ok=True)
            (Path(output)/('mid-cycle-'+rules_kind+'.json')).write_text(json.dumps(proof, ensure_ascii=False, indent=2))
        await close_inference_runtime_if_initialized()
        get_settings.cache_clear()
