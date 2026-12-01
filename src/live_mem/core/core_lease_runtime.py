"""Fail-stop ownership of the deployment-wide Core serving lease."""
import asyncio
import os
import logging
from datetime import datetime
from uuid import uuid4
from hivemind_authority.core_lease import CORE_LEASE_SECONDS

class CoreLeaseSupervisor:
    def __init__(self, lease, *, clock, lease_seconds=CORE_LEASE_SECONDS, quarantine_seconds=40, fail_stop=None):
        if type(lease_seconds) is not int or not 3 <= lease_seconds <= 3600:
            raise ValueError('invalid core lease')
        self.lease, self.clock = lease, clock
        self.lease_seconds, self.quarantine_seconds = lease_seconds, quarantine_seconds
        self.fail_stop = fail_stop or (lambda: os._exit(70))
        self.owner, self.term, self._heartbeat = str(uuid4()), None, None
    async def start(self):
        claim = await asyncio.to_thread(self.lease.acquire, self.owner, self.clock(),
            lease_seconds=self.lease_seconds, quarantine_seconds=self.quarantine_seconds)
        self.term = claim['term']
        self._last_clock, self._lease_until = self.clock(), claim['lease_until']
        self._deadline = self._deadline_for(self._lease_until, self._last_clock, asyncio.get_running_loop().time())
        self._renewed_at = asyncio.get_running_loop().time()
        self._heartbeat = asyncio.create_task(self._renew())
        try:
            if self.clock() < claim['not_before']:
                remaining = (datetime.fromisoformat(claim['not_before']) - datetime.fromisoformat(self.clock())).total_seconds()
                logging.getLogger(__name__).warning('core_lease_wait remaining_seconds=%.1f reason=previous_lease_quarantine', remaining)
            while self.clock() < claim['not_before']:
                remaining = (datetime.fromisoformat(claim['not_before']) - datetime.fromisoformat(self.clock())).total_seconds()
                await asyncio.sleep(min(1, max(0.01, remaining)))
                if self._heartbeat.done():
                    await self._heartbeat
            await asyncio.to_thread(self.check)
        except BaseException:
            await self.close()
            raise
    @staticmethod
    def _deadline_for(lease_until, sampled_at, monotonic_at):
        remaining = (datetime.fromisoformat(lease_until) - datetime.fromisoformat(sampled_at)).total_seconds()
        return monotonic_at + max(0, remaining)
    async def _renew(self):
        from hivemind_authority.protocol import StoreError
        loop = asyncio.get_running_loop()
        margin = min(1.0, self.lease_seconds / 6)
        try:
            while True:
                await asyncio.sleep(self.lease_seconds / 3)
                while True:
                    remaining = self._deadline - loop.time() - margin
                    if remaining <= 0:
                        raise StoreError('lease_lost')
                    sampled_at, started = self.clock(), loop.time()
                    if sampled_at < self._last_clock:
                        raise StoreError('lease_lost')
                    self._last_clock = sampled_at
                    try:
                        claim = await asyncio.wait_for(asyncio.to_thread(self.lease.heartbeat, self.owner, self.term,
                            sampled_at, lease_seconds=self.lease_seconds),
                            timeout=min(self.lease_seconds / 3, remaining))
                    except asyncio.CancelledError:
                        raise
                    except Exception as error:
                        if isinstance(error, StoreError) and str(error) == 'lease_lost':
                            raise
                        remaining = self._deadline - loop.time() - margin
                        if remaining <= 0:
                            raise StoreError('lease_lost') from None
                        await asyncio.sleep(min(0.25, remaining))
                        continue
                    if claim['lease_until'] > self._lease_until:
                        self._deadline = self._deadline_for(claim['lease_until'], sampled_at, started)
                        self._lease_until = claim['lease_until']
                    self._renewed_at = loop.time()
                    if self._deadline <= loop.time() + margin:
                        raise StoreError('lease_lost')
                    break
        except asyncio.CancelledError:
            raise
        except BaseException as error:
            # #3187: the fail-stop is os._exit, which flushes nothing after it.
            # Leave one bounded line naming the lost term and the renewal gap.
            try:
                reason = str(error) if isinstance(error, StoreError) else type(error).__name__
                logging.getLogger(__name__).critical(
                    'core_lease_lost term=%s seconds_since_renewal=%.1f reason=%s',
                    self.term, loop.time() - self._renewed_at, reason[:64])
            except Exception:
                pass
            self.fail_stop()
            raise RuntimeError('core fail-stop returned') from None

    def check(self):
        return self.lease.check(self.owner, self.term, self.clock())

    async def close(self):
        if self._heartbeat is not None:
            self._heartbeat.cancel()
            await asyncio.gather(self._heartbeat, return_exceptions=True)
            self._heartbeat = None
            await asyncio.to_thread(self.lease.release, self.owner, self.term, self.clock())
