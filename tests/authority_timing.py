"""Logical authority clocks qualify only without coverage instrumentation.

Call after functional assertions. Physical SQLite budgets have a separate
explicit oracle in authority_latency.py, required on the reference CI route.
"""
import pytest
from coverage import Coverage

# Budgets that used to judge one sample, or the maximum of a set, take this
# many samples of the same operation and tolerate one of them (#3092). On the
# reference cohort a stall of the shared runner hits one sample at a random
# position, and the first operation of a process carries one-time costs; a
# slowdown that reaches two samples of nine still fails.
REFERENCE_SAMPLES = 9


def qualify_latency(record_property):
    if Coverage.current() is not None:
        record_property('latency_qualification', 'NOT RUN (instrumented clock)')
        pytest.skip('Functional assertions completed; latency NOT RUN (instrumented clock)')
    record_property('latency_qualification', 'plain clock')


def second_worst_ms(samples_ms):
    """Return the statistic judged against the bound: the second-highest sample."""
    if len(samples_ms) != REFERENCE_SAMPLES:
        raise AssertionError(f'{len(samples_ms)} samples, {REFERENCE_SAMPLES} required')
    return sorted(samples_ms)[-2]


def assert_one_outlier_budget(samples_ms, bound_ms, label):
    """Fail when two or more of the samples reach the bound; one may be an outlier."""
    second = second_worst_ms(samples_ms)
    reached = sum(sample >= bound_ms for sample in samples_ms)
    assert second < bound_ms, (
        f'second-worst {label} {second:.3f} ms must be below {bound_ms:g} ms: '
        f'{reached} of {len(samples_ms)} samples reached it, only one isolated outlier is tolerated'
    )
