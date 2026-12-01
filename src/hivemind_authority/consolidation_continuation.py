"""Native job observations; never authorization or an object-effect verdict."""
import re
from uuid import UUID

from .protocol import StoreError, canonical_utc


def empty():
    return dict(version=1, selection=None, metadata=None, effects={})


def _sha(value):
    return type(value) is str and re.fullmatch('[a-f0-9]{64}', value) is not None


def validate(value, space):
    try:
        if (type(value) is not dict or set(value) != set(empty())
                or type(value['version']) is not int or value['version'] != 1
                or type(value['effects']) is not dict):
            raise ValueError
        selection = value['selection']
        keys = []
        if selection is not None:
            from .inference_budget import advance, empty_budget
            from .job_diagnostics import safe_quarantine_counts
            required = {'sources', 'rules_sha256', 'batch_size', 'budget_plan'}
            if (type(selection) is not dict
                    or not required <= set(selection) <= required | {'quarantined_notes'}
                    or type(selection['sources']) is not list or not selection['sources']
                    or not _sha(selection['rules_sha256'])
                    or type(selection['batch_size']) is not int or selection['batch_size'] < 1):
                raise ValueError
            if 'quarantined_notes' in selection:
                counts = selection['quarantined_notes']
                if not counts or safe_quarantine_counts(counts) != counts:
                    raise ValueError
            advance(empty_budget(), 'start', selection['budget_plan'])
            for source in selection['sources']:
                if type(source) is not list or len(source) != 2:
                    raise ValueError
                key, digest = source
                if (type(key) is not str or not key.startswith(space + '/live/')
                        or '/' in key[len(space + '/live/'):]
                        or not key.endswith('.md') or not _sha(digest)):
                    raise ValueError
                keys.append(key)
            if len(set(keys)) != len(keys):
                raise ValueError
        metadata = value['metadata']
        if metadata is not None:
            if (type(metadata) is not dict
                    or set(metadata) != {'baseline_count', 'baseline_notes', 'stamp', 'processed',
                                         'before_sha256', 'after_sha256'}
                    or any(type(metadata[k]) is not int or metadata[k] < 0
                           for k in ('baseline_count', 'baseline_notes'))
                    or metadata['stamp'] is None or not canonical_utc(metadata['stamp'])
                    or type(metadata['processed']) is not list or not metadata['processed']
                    or len(set(metadata['processed'])) != len(metadata['processed'])
                    or not set(metadata['processed']) <= set(keys)
                    or not all(_sha(metadata[k]) for k in ('before_sha256', 'after_sha256'))):
                raise ValueError
        for key, receipts in value['effects'].items():
            if (key not in keys and key not in (space + '/_meta.json', space + '/_synthesis.md')
                    and not key.startswith(space + '/bank/')):
                raise ValueError
            if type(receipts) is not list or not receipts:
                raise ValueError
            for receipt in receipts:
                if (type(receipt) is not dict
                        or set(receipt) != {'event_id', 'attempt_id', 'job_term', 'sha256', 'operation'}
                        or str(UUID(receipt['event_id'])) != receipt['event_id']
                        or str(UUID(receipt['attempt_id'])) != receipt['attempt_id']
                        or UUID(receipt['attempt_id']).version != 4
                        or type(receipt['job_term']) is not int or receipt['job_term'] < 1
                        or receipt['operation'] not in ('put', 'delete')
                        or not _sha(receipt['sha256'])):
                    raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise StoreError('constraint') from None
    return value


def validate_transition(before, after, space):
    before, after = validate(before, space), validate(after, space)
    if before['selection'] is not None and before['selection'] != after['selection']:
        raise StoreError('constraint')
    for key, receipts in before['effects'].items():
        if after['effects'].get(key, [])[:len(receipts)] != receipts:
            raise StoreError('constraint')
    old, new = before['metadata'], after['metadata']
    if old is not None:
        if (new is None or any(new[k] != old[k] for k in ('baseline_count', 'baseline_notes', 'stamp'))
                or new['processed'][:len(old['processed'])] != old['processed']
                or new['processed'] == old['processed'] and new != old
                or new['processed'] != old['processed'] and new['before_sha256'] != old['after_sha256']):
            raise StoreError('constraint')


def advance(value, space, operation, amount):
    import copy
    result = copy.deepcopy(validate(value, space))
    if operation in ('selection', 'metadata'):
        result[operation] = amount
    elif operation == 'effect' and type(amount) is dict and set(amount) == {'key', 'receipt'}:
        receipts = result['effects'].setdefault(amount['key'], [])
        if not receipts or receipts[-1] != amount['receipt']:
            receipts.append(amount['receipt'])
    else:
        raise StoreError('input')
    validate_transition(value, result, space)
    return result
