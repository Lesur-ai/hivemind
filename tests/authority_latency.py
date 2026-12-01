"""Latency oracles; invoked explicitly by the existing OVH qualification job.

Every bound here and in the owners this module qualifies is 1.5 times its
original value: the reference cohort overshot the original bounds on about
ten of sixteen observed attempts without any authority-store change (#3056).
Budgets that judged one sample or a maximum now judge the second-highest of
nine samples, so one isolated outlier cannot fail on its own (#3092).

Ordinary collection keeps the shared functional scenario under coverage.
This file deliberately does not match the default test_*.py collection.
"""
import gc
import os
import sys
from contextlib import contextmanager
from functools import partial
from statistics import median
from time import perf_counter

import pytest

from tests.authority_timing import REFERENCE_SAMPLES, assert_one_outlier_budget, second_worst_ms
from tests.test_authority_snapshot import _sqlite_grant_snapshot_scenario
from tests.store_memory_fixtures import store_runtime


@contextmanager
def _measure_ms(samples):
    # Clear setup GC debt outside the clock. GC and SQLite FULL syncs remain enabled.
    gc.collect()
    started = perf_counter()
    yield
    samples.append((perf_counter() - started) * 1000)


def _durable_flush(tmp_path):
    # Run after the measured operations so it cannot warm the fixture.
    with (tmp_path/'durable-flush-sample').open('xb') as sample:
        sample.write(os.urandom(4096))
        sample.flush()
        started = perf_counter()
        if sys.platform == 'darwin':
            import fcntl
            fcntl.fcntl(sample.fileno(), fcntl.F_FULLFSYNC)
            method = 'F_FULLFSYNC'
        else:
            os.fsync(sample.fileno())
            method = 'fsync'
        return (perf_counter() - started) * 1000, method


@pytest.mark.parametrize('checkpointed', [False, True])
def test_sqlite_grant_and_ten_thousand_row_loader_latency(tmp_path, record_property, checkpointed):
    grant_samples_ms = []
    loader_samples_ms = []
    _sqlite_grant_snapshot_scenario(
        tmp_path, checkpointed, grant_count=REFERENCE_SAMPLES, loader_count=REFERENCE_SAMPLES,
        measure_grant=partial(_measure_ms, grant_samples_ms),
        measure_loader=partial(_measure_ms, loader_samples_ms),
    )
    assert len(grant_samples_ms) == len(loader_samples_ms) == REFERENCE_SAMPLES
    grant_median_ms = median(grant_samples_ms)
    grant_worst_ms = max(grant_samples_ms)
    grant_second_worst_ms = second_worst_ms(grant_samples_ms)
    loader_second_worst_ms = second_worst_ms(loader_samples_ms)
    flush_ms, flush_method = _durable_flush(tmp_path)
    record_property('grant_samples_ms', grant_samples_ms)
    record_property('grant_median_ms', grant_median_ms)
    record_property('grant_worst_ms', grant_worst_ms)
    record_property('grant_second_worst_ms', grant_second_worst_ms)
    record_property('loader_samples_ms', loader_samples_ms)
    record_property('loader_second_worst_ms', loader_second_worst_ms)
    record_property('durable_fsync_ms', flush_ms)
    record_property('durable_fsync_method', flush_method)
    samples = ', '.join(f'{sample:.3f}' for sample in grant_samples_ms)
    loads = ', '.join(f'{sample:.3f}' for sample in loader_samples_ms)
    print(
        f'grant_samples_ms=[{samples}] grant_median_ms={grant_median_ms:.3f} '
        f'grant_worst_ms={grant_worst_ms:.3f} grant_second_worst_ms={grant_second_worst_ms:.3f} '
        f'loader_samples_ms=[{loads}] loader_second_worst_ms={loader_second_worst_ms:.3f} '
        f'durable_fsync_ms={flush_ms:.3f} method={flush_method}'
    )
    # The median is the sustained-slowdown detector; the ceilings tolerate one outlier.
    assert grant_median_ms < 15, f'grant median {grant_median_ms:.3f} ms must be below 15 ms'
    assert_one_outlier_budget(grant_samples_ms, 75, 'grant')
    assert_one_outlier_budget(loader_samples_ms, 150, 'snapshot loader')


@pytest.mark.parametrize('owner', [
    'test_graph_check_median_on_five_hundred_spaces',
    'test_graph_check_median_on_five_hundred_spaces_keeps_system_caller',
    'test_graph_check_median_on_five_hundred_oauth_spaces_with_stale_refresh_rows',
])
def test_graph_check_five_hundred_space_budget(record_property, owner):
    from coverage import Coverage
    from tests import test_authority_reads
    assert Coverage.current() is None, 'Reference clocks require uninstrumented execution'
    getattr(test_authority_reads, owner)(record_property, _qualify=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('store_runtime', ['fake'], indirect=True)
async def test_short_fake_storage_effect_budget(store_runtime, record_property):
    from coverage import Coverage
    from tests.authority_timing import qualify_latency
    from tests.store_memory_fixtures import short_fake_storage_effect_scenario

    assert Coverage.current() is None, 'Reference clocks require uninstrumented execution'
    short_samples_ms = []
    await short_fake_storage_effect_scenario(
        store_runtime, effect_count=REFERENCE_SAMPLES, measure_effect=partial(_measure_ms, short_samples_ms),
    )
    assert len(short_samples_ms) == REFERENCE_SAMPLES
    qualify_latency(record_property)
    short_median_ms = median(short_samples_ms)
    short_worst_ms = max(short_samples_ms)
    short_second_worst_ms = second_worst_ms(short_samples_ms)
    record_property('short_samples_ms', short_samples_ms)
    record_property('short_median_ms', short_median_ms)
    record_property('short_worst_ms', short_worst_ms)
    record_property('short_second_worst_ms', short_second_worst_ms)
    samples = ', '.join(f'{sample:.3f}' for sample in short_samples_ms)
    print(
        f'short_samples_ms=[{samples}] short_median_ms={short_median_ms:.3f} '
        f'short_worst_ms={short_worst_ms:.3f} short_second_worst_ms={short_second_worst_ms:.3f}'
    )
    assert short_median_ms < 15, f'fake SHORT median {short_median_ms:.3f} ms must be below 15 ms'
    # The first effect is included and is the usual outlier (cold process path).
    assert_one_outlier_budget(short_samples_ms, 75, 'fake SHORT effect')


@pytest.mark.parametrize('owner', [
    'test_authority_snapshot_read_during_two_second_write_is_not_blocked',
    'test_graph_check_p95_and_snapshot_admission',
    'test_graph_check_finishes_during_two_second_write',
])
def test_authority_read_microbudgets(tmp_path, record_property, owner):
    from coverage import Coverage
    from tests import test_authority_reads
    assert Coverage.current() is None, 'Reference clocks require uninstrumented execution'
    getattr(test_authority_reads, owner)(tmp_path, record_property, _qualify=True)
