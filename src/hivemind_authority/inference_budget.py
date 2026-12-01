"""Finite consolidation work allowance; provider token usage lives in analytics."""
import re


class BudgetError(ValueError):
    def __init__(self, exhausted=False):
        super().__init__('batch_budget_exhausted' if exhausted else 'batch_budget_invalid')


def empty_budget():
    return dict(version=1, selection=None, units=0, transient_retries=0, calls=0, wait_seconds=0)


def limits(value):
    """Original + corrective request and existing transient delays per admitted unit."""
    return (value['units'] * (2 + value['transient_retries']),
            value['units'] * sum((60, 120, 300)[:value['transient_retries']]))


def validate(value):
    if (type(value) is not dict or set(value) != set(empty_budget())
            or type(value['version']) is not int or value['version'] != 1
            or any(type(value[k]) is not int or not 0 <= value[k] <= 2**63-1
                   for k in ('units', 'transient_retries', 'calls', 'wait_seconds'))
            or value['transient_retries'] > 3):
        raise BudgetError()
    if value['selection'] is None:
        if value != empty_budget():
            raise BudgetError()
    elif (type(value['selection']) is not str or not re.fullmatch('[a-f0-9]{64}', value['selection'])
          or value['units'] == 0):
        raise BudgetError()
    calls, wait = limits(value)
    if calls > 2**63-1 or wait > 2**63-1 or value['calls'] > calls or value['wait_seconds'] > wait:
        raise BudgetError()
    return dict(value)


def _sources(value):
    if (type(value) is not dict or not value or any(
            type(key) is not str or not 1 <= len(key) <= 4096
            or type(digest) is not str or not re.fullmatch('[a-f0-9]{64}', digest)
            for key, digest in value.items())):
        raise BudgetError()
    return value


def advance(value, operation, amount, *, before_sources=None, after_sources=None):
    """Reserve possible work before dispatch; never refund or reset spent work."""
    value = validate(value)
    if operation == 'start':
        if type(amount) is not dict or set(amount) != {'selection', 'units', 'transient_retries'}:
            raise BudgetError()
        planned = validate(dict(empty_budget(), **amount))
        if planned['selection'] is None:
            raise BudgetError()
        if value['selection'] is None:
            validate_transition(value, planned, before_sources=before_sources, after_sources=after_sources)
            return planned
        if any(value[k] != planned[k] for k in amount):
            planned.update(calls=value['calls'], wait_seconds=value['wait_seconds'],
                           units=max(value['units'], planned['units']))
            if type(before_sources) is dict and type(after_sources) is dict:
                # A new source adds at most one original batch and one
                # possible isolated-note unit. Regrouping old work adds none.
                added = max(0, len(after_sources) - len(before_sources))
                planned['units'] = min(planned['units'], value['units'] + 2 * added)
            validate_transition(value, planned, before_sources=before_sources, after_sources=after_sources)
            return planned
        validate_transition(value, value, before_sources=before_sources, after_sources=after_sources)
        return value
    if value['selection'] is None or type(amount) is not int:
        raise BudgetError()
    calls, wait = limits(value)
    if operation == 'call' and amount == 1:
        if value['calls'] >= calls:
            raise BudgetError(exhausted=True)
        value['calls'] += 1
    elif operation == 'wait' and amount in (60, 120, 300)[:value['transient_retries']]:
        if value['calls'] >= calls or value['wait_seconds'] + amount > wait:
            raise BudgetError(exhausted=True)
        value['wait_seconds'] += amount
    else:
        raise BudgetError()
    return value


def validate_transition(before, after, *, before_sources=None, after_sources=None):
    """A generic repository write cannot erase or refill a claimed allowance."""
    before, after = validate(before), validate(after)
    if (after['calls'] < before['calls'] or after['wait_seconds'] < before['wait_seconds']
            or before['selection'] is None and before_sources is not None
            or after['selection'] is None and after_sources is not None):
        raise BudgetError()
    if before['selection'] is None:
        if after_sources is not None:
            _sources(after_sources)
        return
    changed = any(before[k] != after[k] for k in ('selection', 'units', 'transient_retries'))
    if changed:
        # Only newly admitted, verified SHORTs can enlarge the plan. Existing
        # sources and all possibly spent calls/waits remain part of this job.
        if (before_sources is None or after_sources is None):
            raise BudgetError()
        _sources(before_sources)
        _sources(after_sources)
        if (not before_sources.keys() < after_sources.keys()
                or any(after_sources[key] != digest for key, digest in before_sources.items())
                or after['units'] < before['units']
                or after['units'] > before['units'] + 2 * (len(after_sources) - len(before_sources))
                or after['transient_retries'] != before['transient_retries']):
            raise BudgetError()
    elif before_sources != after_sources:
        raise BudgetError()
