"""Local, append-only consolidation evidence. Never a source of protocol truth."""
from __future__ import annotations

import copy
from dataclasses import asdict, replace
from datetime import datetime, timezone
from functools import cache
from hashlib import sha256
import base64
import json
import re
import secrets
import time
from collections import OrderedDict

RECORD_BYTES = 1024 * 1024
OUTPUT_BYTES = 2 * RECORD_BYTES
PENDING_LIMIT = 1000
SCAN_LIMIT = 200
SCAN_BYTES = 8 * 1024 * 1024
PENDING_READS = 200  # pending markers read by one request; a longer discovery resumes by cursor (#3846)
_ID = re.compile(r"[a-f0-9]{64}")
_KEY = re.compile(r"([a-f0-9]{64})\.(prepare|result|partial)\.json")


_PENDING = re.compile(r"pending/([a-f0-9]{64})\.json")
_RECENT = re.compile(r"recent/([0-9]{20})-([a-f0-9]{64})\.json")


class _Scan:
    """Where a pending discovery stands: the last listed key and the smallest candidates so far."""
    __slots__ = ('start','kept','stamps','truncated','binding','at')

    def __init__(self, binding=''):
        self.start = ''; self.kept = []; self.stamps = {}; self.truncated = False; self.binding = binding; self.at = 0.0

    def copy(self):
        private = _Scan(self.binding); private.start = self.start; private.truncated = self.truncated
        private.kept = list(self.kept); private.stamps = dict(self.stamps)
        return private


# Discovery of a long pending backlog spans several requests, each within PENDING_READS marker reads and
# SCAN_BYTES. Its small state lives in process memory only, like the agents roster order (#3846):
# random token -> saved _Scan, never mutated once saved (a request resumes from a private copy). A scan
# not found, bound to another read, expired, evicted or from another process is refused, never guessed.
SCANS = 16
SCAN_SECONDS = 600
_scans: OrderedDict[str, _Scan] = OrderedDict()


class JournalError(ValueError):
    """Closed, content-free diagnostics; never contains notes or backend errors."""


class PreparationCapacityError(JournalError):
    """The new record itself cannot fit, before any work marker is written."""


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def encoded(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError):
        raise JournalError("journal_document") from None


def digest(value):
    return sha256(value.encode("utf8")).hexdigest()


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise JournalError("journal_document")
        result[key] = value
    return result


def decoded(text):
    if type(text) is not str or len(text.encode("utf8")) > RECORD_BYTES:
        raise JournalError("journal_capacity")
    try:
        return json.loads(text, object_pairs_hook=_pairs, parse_constant=lambda _: (_ for _ in ()).throw(JournalError("journal_document")))
    except (ValueError, TypeError):
        raise JournalError("journal_document") from None


def timestamp(value, *, date_only=False):
    try:
        if type(value) is not str:
            raise ValueError
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date_only and len(value) == 10:
            parsed = parsed.replace(tzinfo=timezone.utc)
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        raise JournalError("journal_date") from None


def file_path(value):
    if (type(value) is not str or len(value) > 1024 or "\\" in value
            or not value.endswith(".md") or any(p in ("", ".", "..") or p.startswith(".") for p in value.split("/"))):
        raise JournalError("journal_file")
    return value


def journal_key(key, space):
    prefix = space + "/journal/"
    return key.startswith(prefix) and any(pattern.fullmatch(key[len(prefix):]) for pattern in (_KEY, _PENDING, _RECENT))


GENERATION_LIMIT = 100


def batch_id(notes, generation=0):
    """Identity of a logical batch. Generation 0 is the original v1 identity;
    a later generation names the same exact sources reappearing after an
    earlier batch over them was completely consumed (#1211)."""
    if not notes or len(notes) > 1000:
        raise JournalError("journal_sources")
    if type(generation) is not int or not 0 <= generation < GENERATION_LIMIT:
        raise JournalError("journal_generation")
    sources = [(n["key"], digest(n["content"])) for n in notes]
    if len({key for key, _ in sources}) != len(sources):
        raise JournalError("journal_sources")
    if generation == 0:
        return digest(encoded(sources))
    return digest(encoded({"generation": generation, "sources": sources}))


def _source_record(source, reason=None):
    from .live import _parse_note

    parsed = _parse_note(source['key'], source['content'])
    if parsed is None:
        raise JournalError('journal_sources')
    noted = parsed.get('timestamp')
    try:
        timestamp(noted)
    except JournalError:
        noted = None
    record = dict(id=source['key'].rsplit('/', 1)[-1], key=source['key'], raw=source['content'],
                  content=parsed['content'], agent=parsed['agent'], category=parsed['category'],
                  noted_at=noted, status='integrated' if reason is None else 'discarded')
    if reason is not None:
        record['reason'] = reason
    return record


def _source_bytes(source):
    # The integrated disposition has the smaller representation. Even this
    # lower bound includes both byte-preserved raw and parser-derived content.
    from .control_errors import ControlError

    try:
        record = _source_record(source)
    except (JournalError, ControlError):
        # Keep malformed legacy sources in order for the existing batch
        # preparation refusal. A bad later source cannot stop a valid prefix.
        return 0
    return len(encoded(record).encode('utf8')) + 1


def _prepared_record(identifier, stamp, sources, edits, writes, deletes, plan, prepared):
    return dict(version=1, consolidation_id=identifier, recorded_at=stamp, notes=sources,
                edits=edits, writes=writes, deletes=deletes, plan=plan, prepared=asdict(prepared))


@cache
def _record_frame_bytes():
    """Source-free minimum of a v1 record, including its mandatory fields."""
    from .consolidator import _PreparedNormalBatch

    placeholder_digest = '0' * 64
    record = _prepared_record(
        placeholder_digest, '1970-01-01T00:00:00Z', [], [], [], [],
        dict(file_edits=[], discarded_notes=[], synthesis=''),
        _PreparedNormalBatch((), '', 0, 0, 0, synthesis_md=''),
    )
    record['content_sha256'] = placeholder_digest
    return len(encoded(record).encode('utf8')) - 1  # First source has no comma.


def source_exceeds_capacity(source):
    size = _source_bytes(source)
    return size > 0 and _record_frame_bytes() + size > RECORD_BYTES


class Journal:
    def __init__(self, storage, space_id, write_guard=None):
        if (type(space_id) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", space_id) or ".." in space_id):
            raise JournalError("journal_space")
        self.storage, self.space, self.write_guard = storage, space_id, write_guard
        self.prefix = space_id + "/journal/"

    def key(self, identifier, kind):
        if type(identifier) is not str or _ID.fullmatch(identifier) is None or kind not in ("prepare", "result", "partial"):
            raise JournalError("journal_identifier")
        return f"{self.prefix}{identifier}.{kind}.json"

    def pending_key(self, identifier):
        self.key(identifier, 'prepare')
        return self.prefix + 'pending/' + identifier + '.json'

    def recent_key(self, stamp, identifier):
        digits = timestamp(stamp).strftime('%Y%m%d%H%M%S%f')
        reverse = ''.join(str(9-int(c)) for c in digits)
        return f'{self.prefix}recent/{reverse}-{(1 << 256)-1-int(identifier,16):064x}.json'

    def _forget(self, key):
        release = getattr(self.storage, 'release_journal_observation', None)
        if callable(release): release(key)

    async def _raw(self, key):
        try:
            native = getattr(self.storage, 'read_journal_text', None)
            if callable(native): return await native(key)
            bounded = getattr(self.storage, 'read_exact_bytes', None)
            if callable(bounded):
                value = await bounded(key, max_bytes=RECORD_BYTES)
                try: return None if value is None else value.decode('utf8')
                except UnicodeError: raise JournalError('journal_document') from None
            return await self.storage.get(key)  # MID facade already bounds exact reads.
        finally:
            self._forget(key)

    async def _create(self, key, document):
        raw = encoded(document)
        if len(raw.encode('utf8')) > RECORD_BYTES: raise JournalError('journal_capacity')
        if self.write_guard is not None: await self.write_guard([key])
        try:
            await self.storage.put_create_once(key, raw)
            if await self._raw(key) != raw: raise JournalError('journal_conflict')
        finally:
            self._forget(key)

    def _validate(self, record, identifier):
        from .control_errors import ControlError
        try:
            if record['content_sha256'] != digest(encoded({k:v for k,v in record.items() if k!='content_sha256'})):
                raise JournalError('journal_binding')
            if (type(record) is not dict or record['version'] != 1 or record['consolidation_id'] != identifier
                    or type(record['notes']) is not list or type(record['edits']) is not list
                    or type(record['writes']) is not list or type(record['plan']) is not dict):
                raise JournalError('journal_document')
            timestamp(record['recorded_at'])
            sources = []
            for note in record['notes']:
                if (type(note['raw']) is not str or type(note['content']) is not str
                        or type(note['agent']) is not str or type(note['category']) is not str
                        or note['status'] not in ('integrated','discarded')
                        or not note['key'].startswith(self.space+'/live/')
                        or '/' in note['key'][len(self.space+'/live/'):]
                        or note['id'] != note['key'].rsplit('/',1)[-1]):
                    raise JournalError('journal_document')
                if note.get('noted_at') is not None: timestamp(note['noted_at'])
                if note['status'] == 'discarded' and note.get('reason') not in ('already_in_bank','superseded','obsolete','no_bank_value'):
                    raise JournalError('journal_document')
                sources.append(dict(key=note['key'],content=note['raw']))
            if batch_id(sources, record.get('generation', 0)) != identifier: raise JournalError('journal_binding')
            if 'generation' in record and record['generation'] == 0: raise JournalError('journal_document')
            ids = {n['id'] for n in record['notes']}
            for edit in record['edits']:
                file_path(edit['file'])
                if type(edit['section']) is not str or type(edit['operation']) is not str or not set(edit['notes']) <= ids:
                    raise JournalError('journal_document')
            for write in record['writes']:
                file_path(write['file'])
                if (write['key'] not in (self.space+'/bank/'+write['file'], self.space+'/_synthesis.md')
                        or write['key'] == self.space+'/_synthesis.md' and write['file'] != '_synthesis.md'
                        or _ID.fullmatch(write['after_sha256']) is None
                        or write['before_sha256'] is not None and _ID.fullmatch(write['before_sha256']) is None):
                    raise JournalError('journal_document')
            if 'provenance_before' in record:
                from .auth_authorship import read_envelope, decorate_sources, journal_reference
                rows = record['provenance_before']
                if type(rows) is not list or len({r['key'] for r in rows}) != len(rows):
                    raise JournalError('journal_document')
                for row in rows:
                    if (set(row) != {'key', 'content_sha256', 'envelope'} or
                            row['key'] != self.space + '/_synthesis.md' and not row['key'].startswith(self.space + '/bank/') or
                            _ID.fullmatch(row['content_sha256']) is None):
                        raise JournalError('journal_binding')
                    # Untouched legacy inputs may have opaque bank names. Only
                    # newly prepared writes use the Markdown filename contract.
                    if (row['key'].endswith('/') or '..' in row['key'].split('/')):
                        raise JournalError('journal_binding')
                    envelope = row['envelope']
                    if envelope is not None:
                        if (type(envelope) is not dict or set(envelope) != {'version', 'sources'} or
                                read_envelope(decorate_sources('', envelope['sources'], version=envelope['version'])) != envelope):
                            raise JournalError('journal_binding')
                        if envelope['version'] == 2 and envelope['sources'][0]['key'] != row['key']:
                            raise JournalError('journal_binding')
                prepared = self.prepared(record)
                contents = {self.space + '/bank/' + w.filename: w.content for w in prepared.bank_writes}
                if prepared.bank_writes:
                    contents[self.space + '/_synthesis.md'] = prepared.synthesis_md
                for write in record['writes']:
                    if (digest(contents[write['key']]) != write['after_sha256'] or
                            read_envelope(contents[write['key']]) != dict(version=2, sources=[
                                journal_reference(identifier, write['key'])])):
                        raise JournalError('journal_binding')
                priors = {r['key']: r['content_sha256'] for r in rows}
                if any(priors.get(w['key']) != w['before_sha256'] for w in record['writes']):
                    raise JournalError('journal_binding')
            if len({w['key'] for w in record['writes']}) != len(record['writes']): raise JournalError('journal_document')
            for deletion in record['deletes']:
                if not deletion['key'].startswith(self.space+'/bank/'):
                    raise JournalError('journal_document')
                file_path(deletion['key'][len(self.space+'/bank/'):])
                if _ID.fullmatch(deletion['before_sha256']) is None: raise JournalError('journal_document')
        except JournalError:
            raise
        except (KeyError, TypeError, AttributeError, ValueError, ControlError):
            raise JournalError('journal_document') from None
        return record

    async def provenance(self, reference):
        """Verify one historical file association, without claiming current bytes."""
        from .auth_authorship import journal_reference, read_envelope
        from .control_errors import ControlError
        try:
            if (reference != journal_reference(reference['consolidation_id'], reference['key'])
                    or not reference['key'].startswith(self.space + '/')):
                raise JournalError('journal_binding')
            record = await self.record(reference['consolidation_id'])
            if record is None:
                raise JournalError('journal_unavailable')
            write = next((w for w in record['writes'] if w['key'] == reference['key']), None)
            outcome = await self.outcome(record)
            if write is None or outcome is None or write['key'] not in outcome['verified_keys']:
                raise JournalError('journal_binding')
            prepared = self.prepared(record)
            content = (prepared.synthesis_md if write['file'] == '_synthesis.md' else
                       next(w.content for w in prepared.bank_writes if w.filename == write['file']))
            if (digest(content) != write['after_sha256'] or
                    read_envelope(content) != dict(version=2, sources=[reference])):
                raise JournalError('journal_binding')
            return record
        except (KeyError, TypeError, StopIteration, ControlError):
            raise JournalError('journal_binding') from None

    async def record(self, identifier):
        raw = await self._raw(self.key(identifier,'prepare'))
        return None if raw is None else self._validate(decoded(raw),identifier)

    def marker(self, record):
        value = dict(version=1,consolidation_id=record['consolidation_id'],recorded_at=record['recorded_at'],
                     sources=[[n['key'],digest(n['raw'])] for n in record['notes']])
        if record.get('generation', 0):
            value['generation'] = record['generation']
        return value

    async def _marker(self, identifier):
        raw = await self._raw(self.pending_key(identifier))
        if raw is None: return None
        value = decoded(raw)
        try:
            fields = {'version','consolidation_id','recorded_at','sources'}
            generation = value.get('generation', 0)
            if (set(value) not in (fields, fields | {'generation'}) or value['version'] != 1
                    or ('generation' in value and (type(generation) is not int or not 0 < generation < GENERATION_LIMIT))
                    or value['consolidation_id'] != identifier or not 1 <= len(value['sources']) <= 1000):
                raise JournalError('journal_binding')
            timestamp(value['recorded_at'])
            keys = []
            for key,sha in value['sources']:
                if not key.startswith(self.space+'/live/') or '/' in key[len(self.space+'/live/'):] or _ID.fullmatch(sha) is None:
                    raise JournalError('journal_binding')
                keys.append(key)
            expected = (digest(encoded(value['sources'])) if not generation
                        else digest(encoded({"generation": generation, "sources": [tuple(s) for s in value['sources']]})))
            if len(set(keys)) != len(keys) or expected != identifier:
                raise JournalError('journal_binding')
        except (KeyError,TypeError,ValueError,AttributeError):
            raise JournalError('journal_binding') from None
        return value

    async def _pending(self):
        rows = await self.storage.list_objects(self.prefix+'pending/',max_keys=PENDING_LIMIT+1)
        if len(rows) > PENDING_LIMIT: raise JournalError('journal_pending_capacity')
        result = []; read_bytes = 0
        for row in rows:
            rel = row['Key'][len(self.prefix):]
            match = _PENDING.fullmatch(rel)
            if not match or not journal_key(row['Key'],self.space): raise JournalError('journal_document')
            marker = await self._marker(match[1])
            if marker is None: raise JournalError('journal_unavailable')
            read_bytes += len(encoded(marker).encode('utf8'))
            if read_bytes > SCAN_BYTES:
                raise JournalError('journal_pending_capacity')
            result.append(marker)
        return result

    async def _pending_page(self, lower, upper, after, scan=None, budget=False):
        """The pending markers a read may need, streamed so that no count or size caps the history (#3846).

        Listed ``PENDING_LIMIT`` keys at a time and read one by one (each marker is already bounded),
        only the ``SCAN_LIMIT + 1`` smallest recent keys after ``after`` are kept, each as its
        ``recorded_at`` alone. Returns ``({id: recorded_at}, bound)``: ``bound`` is the recent key up to
        which that list is complete (``''`` when nothing was left out). A marker consumed while the read
        runs is skipped: its record is indexed and read from ``recent/``. The listing must advance
        strictly (sorted, no duplicate, nothing at or before the cursor, no page above the size asked):
        anything else is refused, never read as the end of the list. Only an empty page ends it.

        With ``budget`` one call reads at most ``PENDING_READS`` markers and ``SCAN_BYTES``, then returns
        ``None``: ``scan`` keeps the listing position and the kept candidates for the next call.
        """
        import heapq
        prefix = self.prefix+'pending/'
        scan = _Scan() if scan is None else scan
        reads = read_bytes = 0
        while not budget or (reads < PENDING_READS and read_bytes < SCAN_BYTES):
            asked = min(PENDING_LIMIT,PENDING_READS-reads) if budget else PENDING_LIMIT
            rows = await self.storage.list_objects(prefix,max_keys=asked,**({'start_after':scan.start} if scan.start else {}))
            if not rows: break
            keys = [row['Key'] for row in rows]
            if (len(keys) > asked or keys[0] <= scan.start
                    or any(earlier >= later for earlier,later in zip(keys,keys[1:]))):
                raise JournalError('journal_document')
            for key in keys:
                match = _PENDING.fullmatch(key[len(self.prefix):])
                if not match or not key.startswith(prefix) or not journal_key(key,self.space): raise JournalError('journal_document')
                marker = await self._marker(match[1])
                if marker is not None:
                    read_bytes += len(encoded(marker).encode('utf8'))
                    stamp = timestamp(marker['recorded_at'])
                    recent = self.recent_key(marker['recorded_at'],match[1])
                    if not ((lower and stamp < lower) or (upper and stamp > upper) or (after and recent <= after)):
                        heapq.heappush(scan.kept,(recent,match[1]))
                        scan.stamps[match[1]] = marker['recorded_at']
                        if len(scan.kept) > 2*(SCAN_LIMIT+1):  # memory stays bounded whatever the pending count
                            scan.kept = heapq.nsmallest(SCAN_LIMIT+1,scan.kept); heapq.heapify(scan.kept)
                            scan.stamps = {identifier:scan.stamps[identifier] for _,identifier in scan.kept}; scan.truncated = True
                scan.start = key; reads += 1  # the position moves only past a key fully handled
                if read_bytes >= SCAN_BYTES: break
        else:
            return None
        smallest = heapq.nsmallest(SCAN_LIMIT+1,scan.kept)
        bound = smallest[-1][0] if scan.truncated or len(scan.kept) > SCAN_LIMIT+1 else ''
        return {identifier:scan.stamps[identifier] for _,identifier in smallest}, bound

    @staticmethod
    def _scan(token, binding):
        held = _scans.get(token)
        if held is None or held.binding != binding or time.monotonic() - held.at > SCAN_SECONDS: raise JournalError('journal_cursor')
        return held.copy()

    @staticmethod
    def _keep(scan):
        now_ = time.monotonic()
        for stale in [t for t,held in _scans.items() if now_ - held.at > SCAN_SECONDS]: _scans.pop(stale,None)
        token = secrets.token_hex(32); scan.at = now_; _scans[token] = scan
        while len(_scans) > SCANS: _scans.popitem(last=False)
        return token

    async def _ensure_indexes(self, record):
        await self._create(self.pending_key(record['consolidation_id']),self.marker(record))
        await self._create(self.recent_key(record['recorded_at'],record['consolidation_id']),
            dict(version=1,consolidation_id=record['consolidation_id'],recorded_at=record['recorded_at']))

    async def outcome(self, record):
        identifier = record['consolidation_id']
        for kind, status in (('result','applied'),('partial','partial')):
            raw = await self._raw(self.key(identifier,kind))
            if raw is None: continue
            value = decoded(raw)
            try:
                if (value['version'] != 1 or value['preparation_sha256'] != digest(encoded(record))
                        or value['application_status'] != status or type(value['verified_keys']) is not list
                        or type(value['result']) is not dict
                        or not set(value['verified_keys']) <= {w['key'] for w in record['writes']}):
                    raise JournalError('journal_binding')
                if status == 'applied' and (value['result'].get('status') != 'ok' or set(value['verified_keys']) != {w['key'] for w in record['writes']}):
                    raise JournalError('journal_binding')
            except (KeyError,TypeError,AttributeError): raise JournalError('journal_binding') from None
            return value
        return None

    async def consumed(self, record):
        continuation = getattr(self.storage, 'continuation', None)
        if continuation is not None and continuation.holds(record):
            # Keep raw-source evidence until the full native result is durable.
            return False
        outcome = await self.outcome(record)
        if outcome is None or outcome['application_status'] != 'applied': return False
        for note in record['notes']:
            if await self.storage.get(note['key']) is not None: return False
            self._forget(note['key'])
        key = self.pending_key(record['consolidation_id'])
        if await self._raw(key) is not None:
            if self.write_guard is not None: await self.write_guard([key])
            delete_pending = getattr(self.storage,'delete_journal_pending',None)
            if callable(delete_pending): await delete_pending(key)
            else: await self.storage.delete(key)
            if await self._raw(key) is not None: raise JournalError('journal_cleanup_pending')
        self._forget(key)
        return True

    async def release_if_consumed(self, key):
        """Whether no unfinished batch holds ``key`` (#1211 restore barrier).

        A marker left behind by an interrupted cleanup is retired here through
        the same proof as ``batches``: applied, verified outcome and every
        source observed absent. Truly unfinished work keeps holding the key.
        """
        for marker in await self._pending():
            if key not in {source for source,_ in marker['sources']}:
                continue
            record = await self.record(marker['consolidation_id'])
            if record is None or not await self.consumed(record):
                return False
        return True

    async def batches(self, notes, size):
        """Only unfinished work participates; applied history is never scanned."""
        selected = {n['key']:n for n in notes}
        groups, used = [], set()
        for marker in sorted(await self._pending(),key=lambda m:(m['recorded_at'],m['consolidation_id'])):
            keys = [key for key,_ in marker['sources']]
            record = await self.record(marker['consolidation_id'])
            if record is not None and await self.consumed(record): continue
            outcome = await self.outcome(record) if record is not None else None
            if not selected.keys() & set(keys):
                # The bank/synthesis is shared by every agent. No new plan may
                # overtake unfinished work and invalidate its retained preimages.
                if outcome is None or outcome['application_status'] != 'applied':
                    raise JournalError('journal_selection_required')
                continue
            if used.intersection(keys): raise JournalError('journal_binding')
            original = {n['key']:n['raw'] for n in record['notes']} if record is not None else {}
            group = []
            for key,sha in marker['sources']:
                source = selected.get(key)
                if source is None:
                    live = await self.storage.get(key)
                    if live is not None: raise JournalError('journal_selection_required')
                    if outcome is None or outcome['application_status'] != 'applied' or key not in original:
                        raise JournalError('journal_recovery_required')
                    source = dict(key=key,content=original[key])
                if digest(source['content']) != sha: raise JournalError('journal_sources_changed')
                group.append(source)
            used.update(keys); groups.append((group,keys))
        frame_bytes = _record_frame_bytes()
        fresh, source_bytes = [], frame_bytes
        for note in notes:
            if note['key'] in used:
                continue
            note_bytes = _source_bytes(note)
            if note_bytes and frame_bytes + note_bytes > RECORD_BYTES:
                raise JournalError('journal_source_capacity')
            if fresh and (len(fresh) >= size or source_bytes + note_bytes > RECORD_BYTES):
                groups.append((fresh, [n['key'] for n in fresh]))
                fresh, source_bytes = [], frame_bytes
            fresh.append(note)
            source_bytes += note_bytes
        if fresh:
            groups.append((fresh, [n['key'] for n in fresh]))
        return groups

    async def pending_source_keys(self):
        """Keep held sources on the journal's original recovery path."""
        return {key for marker in await self._pending() for key, _ in marker['sources']}

    async def identity(self, notes):
        """Current generation and identifier for exactly these sources.

        A recorded batch is reused (resume, or an applied batch still awaiting
        source cleanup) only while its pending marker is held. Once retired,
        every source was observed consumed: the same exact sources reappearing
        (restored from the SHORT trash or a backup) are new work, never a
        replay of the earlier decision (#1211). History stays immutable.
        """
        for generation in range(GENERATION_LIMIT):
            identifier = batch_id(notes, generation)
            record = await self.record(identifier)
            if record is None:
                if (await self._raw(self.key(identifier,'result')) is not None
                        or await self._raw(self.key(identifier,'partial')) is not None):
                    raise JournalError('journal_binding')
                return generation, identifier
            if await self._marker(identifier) is not None:
                return generation, identifier
            outcome = await self.outcome(record)
            if outcome is None or outcome['application_status'] != 'applied':
                return generation, identifier
        raise JournalError('journal_generation')

    async def held(self, notes):
        """Whether a pending marker reserves exactly these sources (read-only).

        Such work must finish under its own identity: only that identity's
        applied outcome retires the marker (#1783).
        """
        _, identifier = await self.identity(notes)
        return await self._marker(identifier) is not None

    async def previous(self, notes):
        _, identifier = await self.identity(notes)
        record = await self.record(identifier)
        if record is None:
            return None
        outcome = await self.outcome(record)
        if outcome is None or outcome['application_status'] != 'applied':
            # Resume only retained values; unrelated current bytes are never overwritten.
            targets = [(w['key'],(w['before_sha256'],w['after_sha256'])) for w in record['writes']]
            targets += [(d['key'],(d['before_sha256'],None)) for d in record['deletes']]
            for key, allowed in targets:
                bounded = getattr(self.storage,'read_exact_bytes',None)
                if callable(bounded):
                    raw = await bounded(key,max_bytes=RECORD_BYTES)
                    current = None if raw is None else sha256(raw).hexdigest()
                else:
                    raw = await self.storage.get(key)
                    current = None if raw is None else digest(raw)
                if current not in allowed:
                    raise JournalError('journal_recovery_required')
            await self._ensure_indexes(record)
            return record,None
        await self._ensure_indexes(record)
        result = copy.deepcopy(outcome['result'])
        result['_deferred_note_keys'] = tuple(result.get('_deferred_note_keys',()))
        result['_deferred_dispositions'] = tuple(tuple(v) for v in result.get('_deferred_dispositions',()))
        for field in ('llm_tokens_used','llm_prompt_tokens','llm_completion_tokens','bank_files_created','bank_files_updated','operations_applied'):
            result[field] = 0
        result['synthesis_written'] = False
        return record,result

    @staticmethod
    def prepared(record):
        from .consolidator import _PreparedNormalBatch, _PreparedNormalBankWrite
        try:
            data = copy.deepcopy(record['prepared']); writes = []
            for write in data.pop('bank_writes'):
                for field in ('cleanup_keys','notes','recoveries'): write[field] = tuple(write[field])
                writes.append(_PreparedNormalBankWrite(**write))
            for field in ('notes_applied','notes_discarded','recovered_operations'): data[field] = tuple(data[field])
            data['discard_reasons'] = tuple(tuple(v) for v in data['discard_reasons'])
            return _PreparedNormalBatch(bank_writes=tuple(writes),**data)
        except (KeyError,TypeError,AttributeError): raise JournalError('journal_document') from None

    async def prepare(self, notes, plan, prepared, bank_files, synthesis_before=None):
        from .consolidator import _normal_synthesis_markdown
        generation, identifier = await self.identity(notes); old = await self.record(identifier)
        marker = await self._marker(identifier)
        stamp = old['recorded_at'] if old else marker['recorded_at'] if marker else now()
        sources, edits = [], []
        reasons = dict(prepared.discard_reasons)
        for index,source in enumerate(notes,1):
            if not source['key'].startswith(self.space+'/live/'): raise JournalError('journal_sources')
            sources.append(_source_record(source, reasons.get(index)))
        for edit in plan['file_edits']:
            for op in edit['operations'] if edit['action']=='edit' else [edit]:
                edits.append(dict(file=file_path(edit['filename']),section=op.get('heading',''),operation=op.get('type',edit['action']),
                    notes=[sources[i-1]['id'] for i in op.get('notes',[])],content=op.get('content','')))
        before = {v['key']:v['content'] for v in bank_files}
        observed_synthesis = await self.storage.get(self.space+'/_synthesis.md')
        if synthesis_before is not None and synthesis_before != (observed_synthesis or ''):
            raise JournalError('journal_sources_changed')
        synthesis_before = observed_synthesis
        deletes = [dict(key=key,before_sha256=digest(before[key]))
                   for write in prepared.bank_writes for key in write.cleanup_keys]
        writes = [dict(file=w.filename,key=self.space+'/bank/'+w.filename,
            before_sha256=digest(before[self.space+'/bank/'+w.filename]) if self.space+'/bank/'+w.filename in before else None,
            after_sha256=digest(w.content)) for w in prepared.bank_writes]
        if prepared.bank_writes:
            synthesis = _normal_synthesis_markdown(prepared,len(notes),stamp)
            decorate = getattr(self.storage,'decorate_synthesis',None)
            if callable(decorate): synthesis = decorate(synthesis)
            prepared = replace(prepared,synthesis_md=synthesis)
            writes.append(dict(file='_synthesis.md',key=self.space+'/_synthesis.md',
                before_sha256=None if synthesis_before is None else digest(synthesis_before),after_sha256=digest(synthesis)))
        record = _prepared_record(identifier, stamp, sources, edits, writes, deletes, plan, prepared)
        from .auth_authorship import read_envelope
        if any((read_envelope(w.content) or {}).get('version') == 2 for w in prepared.bank_writes):
            prior = dict(before)
            if synthesis_before is not None:
                prior[self.space + '/_synthesis.md'] = synthesis_before
            rows = []
            for key, content in sorted(prior.items()):
                envelope = read_envelope(content)
                if envelope and envelope['version'] == 2:
                    if envelope['sources'][0]['key'] != key:
                        raise JournalError('journal_binding')
                    await self.provenance(envelope['sources'][0])
                rows.append(dict(key=key, content_sha256=digest(content), envelope=envelope))
            record['provenance_before'] = rows
        if generation:
            record['generation'] = generation
        record['content_sha256'] = digest(encoded(record))
        raw = encoded(record)
        if len(raw.encode('utf8')) > RECORD_BYTES:
            raise PreparationCapacityError('journal_capacity')
        record = decoded(raw); self._validate(record,identifier)
        if old is not None and old != record: raise JournalError('journal_conflict')
        # Work identity is durable before the immutable preparation or any bank effect.
        await self._create(self.pending_key(identifier),self.marker(record))
        await self._create(self.key(identifier,'prepare'),record)
        await self._ensure_indexes(record)
        return record

    async def finish(self, record, result):
        verified = []
        for write in record['writes']:
            value = await self.storage.get(write['key'])
            if value is not None and digest(value) == write['after_sha256']: verified.append(write['key'])
        cleaned = all([await self.storage.get(d['key']) is None for d in record['deletes']])
        applied = result.get('status') == 'ok' and cleaned and set(verified) == {w['key'] for w in record['writes']}
        outcome = dict(version=1,preparation_sha256=digest(encoded(record)),application_status='applied' if applied else 'partial',
            verified_keys=verified,result=result)
        if applied:
            await self._create(self.key(record['consolidation_id'],'result'),outcome)
        else:
            previous = await self.outcome(record)
            if previous is not None and previous['application_status'] == 'applied': raise JournalError('journal_conflict')
            if previous is None: await self._create(self.key(record['consolidation_id'],'partial'),outcome)
        if result.get('status') == 'ok' and not applied: raise JournalError('journal_verification_failed')

    def cursor(self, key, gap=False, scan=''):
        """An opaque position: the index key (below ``recent/``) of the last record consumed.

        ``gap`` records that a record could not be read yet earlier in this read: every
        later page of it then answers ``partial`` too, so the gap is never silent.
        """
        raw = json.dumps({'v': 1, **({'after': key[len(self.prefix):]} if key else {}), **({'p': 1} if gap else {}),
                          **({'s': scan} if scan else {})}, separators=(',', ':')).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip('=')

    def after(self, cursor):
        """The ``(index key, gap, scan)`` a cursor stands after; a cursor this server did not issue is refused.

        ``scan`` names a pending discovery still in progress (empty once it is complete).
        """
        try:
            if type(cursor) is not str or not 1 <= len(cursor) <= 512 or not re.fullmatch(r'[A-Za-z0-9_-]+', cursor):
                raise ValueError
            value = json.loads(base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)))
            if (type(value) is not dict or not {'v'} <= set(value) <= {'v', 'after', 'p', 's'} or value['v'] != 1
                    or not {'after', 's'} & set(value)
                    or value.get('p', 1) != 1 or type(value.get('p', 1)) is not int
                    or ('after' in value and (type(value['after']) is not str or _RECENT.fullmatch(value['after']) is None))
                    or ('s' in value and (type(value['s']) is not str or _ID.fullmatch(value['s']) is None))):
                raise ValueError
        except (ValueError, TypeError):
            raise JournalError('journal_cursor') from None
        return (self.prefix + value['after'] if 'after' in value else ''), 'p' in value, value.get('s', '')

    def _scan_token(self, lower, upper, after):
        """One discovery per read position: the same read always names the same scan."""
        return digest(encoded([self.prefix, lower and lower.isoformat(), upper and upper.isoformat(), after]))

    async def query(self, *, text='', file='', section='', from_='', to='', limit=20, cursor=''):
        if section and not file: return dict(status='error',message='journal_section_requires_file')
        if file: file_path(file)
        if any(type(v) is not str or len(v)>1024 for v in (text,section,from_,to)) or type(limit) is not int or not 1<=limit<=100:
            raise JournalError('journal_query')
        lower,upper = timestamp(from_,date_only=True) if from_ else None,timestamp(to,date_only=True) if to else None
        if lower and upper and lower>upper: raise JournalError('journal_date')
        after, gap, token = self.after(cursor) if cursor else ('', False, '')
        direct = await self.record(text.lower()) if _ID.fullmatch(text.lower()) else None
        if _ID.fullmatch(text.lower()):
            # Exact batch lookup is also the CLI show path, independent of age.
            marker = await self._marker(text.lower())
            if direct is None and (await self._raw(self.key(text.lower(),'result')) is not None or await self._raw(self.key(text.lower(),'partial')) is not None):
                raise JournalError('journal_binding')
            pending = {text.lower():marker['recorded_at']} if marker else {}; rows = []; limit_key = ''
        else:
            binding = self._scan_token(lower,upper,after)
            scan = self._scan(token,binding) if token else _Scan(binding)
            found = await self._pending_page(lower,upper,after,scan,budget=True)
            if found is None:
                # Discovery is not finished: progress only, nothing is returned before the order is known.
                return dict(status='ok',entries=[],has_more=True,partial=True,history_complete=False,history_start=None,
                            next_cursor=self.cursor(after,gap,self._keep(scan)))
            pending, limit_key = found
            start = max(self.recent_key(upper.isoformat(),'0'*64).rsplit('-',1)[0]+'-' if upper else '', after)
            seek = {'start_after':start} if start else {}
            rows = await self.storage.list_objects(self.prefix+'recent/',max_keys=SCAN_LIMIT+1,**seek)
        candidates = {}; indexed = set()
        for row in rows[:SCAN_LIMIT]:
            key = row['Key']; match = _RECENT.fullmatch(key[len(self.prefix):])
            if not match or not journal_key(key,self.space): raise JournalError('journal_document')
            identifier = f'{(1 << 256)-1-int(match[2],16):064x}'
            candidates[identifier] = key; indexed.add(identifier)
        # More index rows than one scan: only the records up to the last listed row are
        # taken now, so the cursor after them never skips an unlisted row (#3780).
        horizon = rows[SCAN_LIMIT-1]['Key'] if len(rows) > SCAN_LIMIT else ''
        if limit_key:
            # Pending markers left out: nothing past the last one kept is known yet.
            horizon = min(horizon,limit_key) if horizon else limit_key
            candidates = {i:k for i,k in candidates.items() if k <= horizon}
        candidates.update({identifier:key for identifier,recorded_at in pending.items()
                           for key in [self.recent_key(recorded_at,identifier)] if not horizon or key <= horizon})
        if direct is not None: candidates = {direct['consolidation_id']:self.recent_key(direct['recorded_at'],direct['consolidation_id'])}
        result = dict(status='ok',entries=[],has_more=False,partial=gap,history_complete=False,history_start=None,next_cursor='')
        read_bytes = 0
        consumed = ''  # the last candidate fully handled: where the next page resumes
        def stop(position):
            result.update(partial=True,has_more=True,next_cursor=self.cursor(position,gap) if position else '')
        for scanned,(identifier,key) in enumerate(sorted(candidates.items(),key=lambda pair:pair[1]),1):
            previous = consumed
            if scanned > SCAN_LIMIT:
                stop(previous); break
            record = await self.record(identifier)
            if record is None:
                if identifier in indexed: raise JournalError('journal_binding')
                # Not readable yet (a marker written before its record, or an interrupted
                # preparation): partial, to retry later; it never makes a page that has no next one.
                gap = True; result['partial'] = True; consumed = key; continue
            if self.recent_key(record['recorded_at'],identifier) != key: raise JournalError('journal_binding')
            read_bytes += len(encoded(record).encode('utf8'))
            if read_bytes > SCAN_BYTES:
                stop(previous); break
            stamp = timestamp(record['recorded_at'])
            if lower and stamp<lower: return result
            if upper and stamp>upper: consumed = key; continue
            edits = [e for e in record['edits'] if (not file or e['file']==file) and (not section or e['section']==section)]
            if file and not edits: consumed = key; continue
            notes = record['notes']
            if file:
                attributed = {n for e in edits for n in e['notes']}; notes = [n for n in notes if n['id'] in attributed]
            if text and text.lower() not in identifier and not any(text.lower() in n['content'].lower() for n in notes): consumed = key; continue
            if len(result['entries']) == limit:
                result.update(has_more=True,next_cursor=self.cursor(previous,gap) if previous else ''); break
            outcome = await self.outcome(record)
            row = dict(consolidation_id=identifier,recorded_at=record['recorded_at'],
                application_status=outcome['application_status'] if outcome else 'pending',
                notes=[{k:v for k,v in n.items() if k not in ('raw','key')} for n in notes],
                edits=[{**{k:v for k,v in e.items() if k!='content'},'verification':
                    'verified' if outcome and self.space+'/bank/'+e['file'] in outcome['verified_keys'] else 'unknown'} for e in edits])
            if 'provenance_before' in record:
                from .auth_authorship import read_any_author
                row['provenance_before'] = record['provenance_before']
                row['writes'] = record['writes']
                for projected, original in zip(row['notes'], notes):
                    author = read_any_author(original['raw'])
                    projected['content_sha256'] = digest(original['raw'])
                    if author is not None:
                        projected['authorship'] = asdict(author)
            result['entries'].append(row)
            if len(encoded({**result,'has_more':True,'partial':True}).encode('utf8')) > OUTPUT_BYTES:
                result['entries'].pop(); stop(previous); break
            consumed = key
        else:
            if horizon: stop(horizon)
        return result

    async def purge(self):
        """Caller holds the existing authenticated offline maintenance exclusion."""
        cursor = ''
        while True:
            seek = {'start_after':cursor} if cursor else {}
            rows = await self.storage.list_objects(self.prefix,max_keys=200,**seek)
            if not rows: break
            keys = [row['Key'] for row in rows]
            if keys != sorted(set(keys)) or keys[-1] <= cursor or any(not journal_key(key,self.space) for key in keys):
                raise JournalError('journal_purge_inventory')
            cursor = keys[-1]
        deleted = 0
        while True:
            rows = await self.storage.list_objects(self.prefix,max_keys=200)
            if not rows: break
            if any(not journal_key(row['Key'],self.space) for row in rows): raise JournalError('journal_purge_inventory')
            for row in rows:
                if self.write_guard is not None: await self.write_guard([row['Key']])
                await self.storage.delete(row['Key'])
                if await self._raw(row['Key']) is not None: raise JournalError('journal_purge_readback')
                deleted += 1
        return dict(status='ok',deleted=deleted,scope='active_journal_only')
