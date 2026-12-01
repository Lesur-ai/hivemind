"""Opt-in shipped-SQLite fault witness; mutates only its own temporary child.

Run in the runtime image with this script mounted read-only and a private local
volume at /data/operational. It never opens an existing deployment database.
"""
import asyncio,json,os,sqlite3,time
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime,timezone
from contextlib import contextmanager
import tempfile
import atexit
from live_mem.core.operational import initialize,OperationalRuntime
from hivemind_storage.operational import OperationalStore,PendingEvent,ProjectionCheckpoint,ProjectionRow,CommitUnknown
from hivemind_storage.sqlite import StoreError,runtime_info

probe = tempfile.TemporaryDirectory(prefix='op1-proof-', dir='/data/operational')
atexit.register(probe.cleanup)
cfg=SimpleNamespace(operational_directory=str(Path(probe.name).resolve()))
initialize(cfg)
identity=json.loads(Path(cfg.operational_directory, 'instance.json').read_text())['instance_id']
path=Path(cfg.operational_directory, 'operational.db')
def event(key,payload=b'kept'):
 return PendingEvent(key,'space','incarnation','core.short','r1',datetime(2026,10,30,tzinfo=timezone.utc),payload)
for committed in (False,True):
 key='crash-'+str(committed)
 pid=os.fork()
 if pid==0:
  s=OperationalStore(path,deployment_id=identity)
  def crash(c):
   if committed:c.commit()
   os._exit(77)
  s._commit=crash;s.append_pending(event(key));os._exit(99)
 _,status=os.waitpid(pid,0);assert os.waitstatus_to_exitcode(status)==77
 s=OperationalStore(path,deployment_id=identity)
 assert any(e.event_id==key for e in s.pending()) is committed
 s.close()
s=OperationalStore(path,deployment_id=identity)
s.append_pending(event('keep'))
cp=ProjectionCheckpoint('analytics','g1','r1','p1')
s.apply_projection(cp,(ProjectionRow('day','r1',b'value'),),expected=None)
s.reset_projection('analytics',expected=cp)
assert any(e.event_id=='keep' for e in s.pending())
original=s._connection
with original() as connection:
 previous_limit=connection.execute('PRAGMA max_page_count').fetchone()[0]
@contextmanager
def full(**kwargs):
 with original(**kwargs) as c:
  c.execute('PRAGMA max_page_count='+str(c.execute('PRAGMA page_count').fetchone()[0]))
  yield c
s._connection=full
try:
 s.append_pending(event('full',b'x'*65536));raise AssertionError('disk full accepted')
except StoreError as e:assert str(e)=='store_full'
s._connection=original
with original() as connection:
 assert connection.execute(f'PRAGMA max_page_count={previous_limit}').fetchone()[0]==previous_limit
assert not any(e.event_id=='full' for e in s.pending())
s.busy_timeout_ms=40
with sqlite3.connect(path,isolation_level=None) as blocker:
 blocker.execute('BEGIN IMMEDIATE');at=time.monotonic()
 try:s.append_pending(event('blocked'));raise AssertionError('lock accepted')
 except StoreError as e:assert str(e)=='store_busy'
 assert time.monotonic()-at<1;blocker.rollback()
s.close()
async def owned():
 r=OperationalRuntime(cfg);await r.start()
 blocker=sqlite3.connect(path,isolation_level=None);blocker.execute('BEGIN IMMEDIATE')
 h=r.begin('append_pending',event('cancelled'));w=asyncio.create_task(h.wait())
 await asyncio.sleep(.02);w.cancel()
 try:await w
 except asyncio.CancelledError:pass
 assert not h.done
 blocker.rollback();blocker.close();await r.close();assert await h.wait() is True
 r=OperationalRuntime(cfg);await r.start()
 assert any(e.event_id=='cancelled' for e in await r.begin('pending').wait())
 await r.close()
asyncio.run(owned())
# Corruption discovered after startup must fail the idempotent replay read too.
s=OperationalStore(path,deployment_id=identity)
with sqlite3.connect(path) as c:c.execute("UPDATE pending SET export_revision=? WHERE event_id='keep'",('x'*2000,))
try:s.append_pending(event('keep'));raise AssertionError('corrupt receipt accepted')
except StoreError as e:assert str(e)=='store_corrupt'
assert s.status.state=='degraded'
s.close()
with sqlite3.connect(path) as c:c.execute("UPDATE pending SET export_revision=NULL WHERE event_id='keep'")
with sqlite3.connect(path) as c:c.execute('PRAGMA user_version=999')
try:OperationalStore(path,deployment_id=identity);raise AssertionError('version accepted')
except StoreError as e:assert str(e)=='store_schema'
with sqlite3.connect(path) as c:c.execute('PRAGMA user_version=2');c.execute("UPDATE pending SET payload=x'00' WHERE event_id='keep'")
try:OperationalStore(path,deployment_id=identity);raise AssertionError('corruption accepted')
except StoreError as e:assert str(e)=='store_corrupt'
print(json.dumps(dict(runtime=runtime_info(),oracles=['commit-before','commit-after','projection-preserves-pending','disk-full','lock-timeout','owned-cancellation','restart','future-version','payload-corruption','receipt-corruption'],result='PASS')))
