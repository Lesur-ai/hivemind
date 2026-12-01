import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AlertDialog, AlertDialogClose, Button, Card, Lozenge } from '@lesur-ai/hivemind-ui';
import { useDrawerFocus } from './Tenants.jsx';
import { uuid4 } from './requestId.js';
import { request } from './browserAccess.js';

const kinds = {
  rebuild_failed: ['Archive rebuild failed', 'Inspect the rebuild result before retrying.'],
  capture_blocked: ['Archive capture blocked', 'Inspect the retained capture and its last processing error.'],
  graph_unavailable: ['Graph service unavailable', 'Check the Graph service and refresh its status.'],
  index_unavailable: ['Vault index unavailable', 'Check the archive service and refresh its status.'],
  needs_rebuild: ['Vault index needs rebuilding', 'Rebuild the archive search index.'],
  rebuilding: ['Vault index rebuilding', 'Wait for index activation.'],
};
const reasons = {
  static_profile_mismatch: 'The embedding profile changed.',
  source_object_mismatch: 'Source objects do not match the archive catalog.',
  invalid_output: 'The model returned invalid output.',
};
const priority = Object.keys(kinds);

export function spaceIncidents(space) {
  return (space.health?.incidents || []).filter(incident => Object.hasOwn(kinds, incident.kind));
}

export function IncidentDetail({ incident }) {
  return <><strong>{kinds[incident.kind]?.[0]}</strong>
    <small>{reasons[incident.reason] || (incident.reason ? incident.reason.replaceAll('_', ' ') : kinds[incident.kind]?.[1])}</small></>;
}

// Scan independently of the history period. Each read rechecks the operator
// and exact space incarnation. A targeted refresh never rewinds a long scan.
export function useOperatorHealth(tenant, refreshKey, onRefusal) {
  const [scan, setScan] = useState(null);
  const targeted = useRef(null);
  const fullScan = useRef(null);
  const retry = useCallback(ids => targeted.current?.(ids), []);
  useEffect(() => {
    if (!tenant) { setScan(null); return; }
    const controller = new AbortController();
    const { signal } = controller;
    let sequence = 0;
    const inFlight = new Set();
    setScan({ tenant, samples: new Map(), done: false, error: false });
    async function load(params, ids, observed) {
      const serial = ++sequence;
      const data = await request('operations?' + params, undefined, signal);
      if (signal.aborted) return null;
      if (data.tenant_id !== tenant) {
        controller.abort(); onRefusal(); return null;
      }
      for (const row of data.spaces) observed?.add(row.space_id);
      const at = Date.now();
      setScan(old => {
        if (signal.aborted || old?.tenant !== tenant) return old;
        const samples = new Map(old.samples);
        for (const row of data.spaces) {
          if ((samples.get(row.space_id)?.serial || 0) <= serial)
            samples.set(row.space_id, { ...row, at, serial });
        }
        // A targeted read may no longer admit the requested incarnation.
        for (const id of ids) if (!data.spaces.some(s => s.space_id === id)
          && (samples.get(id)?.serial || 0) <= serial) samples.set(id, { serial });
        return { ...old, samples };
      });
      return data.next_space;
    }
    function failure(error) {
      if (signal.aborted) return;
      if (error.refused) { controller.abort(); onRefusal(); }
      else setScan(old => old && { ...old, error: true });
    }
    targeted.current = async ids => {
      const wanted = [...new Set(ids)].filter(id => !inFlight.has(id));
      for (const id of wanted) inFlight.add(id);
      try {
        for (let i = 0; i < wanted.length && !signal.aborted; i += 8) {
          const batch = wanted.slice(i, i + 8);
          await load(new URLSearchParams(batch.map(id => ['health_space', id])), batch);
        }
      } catch (error) { failure(error); }
      finally { for (const id of wanted) inFlight.delete(id); }
    };
    let scanning = false, queued = false;
    let after = '', started = 0;
    const observed = new Set();
    fullScan.current = async () => {
      if (signal.aborted) return;
      if (scanning) { queued = true; return; }
      if (!after) { observed.clear(); started = sequence; }
      scanning = true;
      let completed = false;
      setScan(old => old && { ...old, error: false, done: false });
      try {
        const seen = new Set();
        do {
          seen.add(after);
          const next = await load(new URLSearchParams({ health_after: after }), [], observed);
          if (signal.aborted) return;
          if (next && seen.has(next)) throw Error('Invalid space cursor');
          after = next || '';
        } while (after);
        // Retired or excluded spaces disappear from the completed traversal.
        // Keep newer targeted observations which raced this traversal.
        completed = true;
        const verified = new Set(observed), cutoff = started;
        setScan(old => {
          if (!old || signal.aborted) return old;
          const samples = new Map(old.samples);
          for (const [id, sample] of samples) {
            if (!verified.has(id) && sample.serial <= cutoff) samples.delete(id);
          }
          return { ...old, samples, done: true };
        });
      } catch (error) { failure(error); }
      finally {
        scanning = false;
        if (queued && completed && !signal.aborted) { queued = false; void fullScan.current(); }
      }
    };
    return () => { controller.abort(); targeted.current = null; fullScan.current = null; };
  }, [tenant, onRefusal]);
  useEffect(() => { void fullScan.current?.(); }, [tenant, refreshKey]);
  return [scan?.tenant === tenant ? scan : null, retry, () => fullScan.current?.()];
}

export function MemoryIncidents({ spaces, current, openSpace, refresh, now, formatAge, progress, onRetry }) {
  const [expanded, setExpanded] = useState(false);
  const [inspected, setInspected] = useState(null);
  const [confirm, setConfirm] = useState(null);
  const [busy, setBusy] = useState(null);
  const [message, setMessage] = useState('');
  const section = useRef(null);
  const sending = useRef(false);
  const restoreFocus = useRef(false);
  useDrawerFocus(!!message, section, () => {
    if (!restoreFocus.current) return null;
    restoreFocus.current = false;
    return document.activeElement === document.body ? section.current : null;
  });
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const rows = spaces.flatMap(space => spaceIncidents(space).map(i => ({ space, ...i })))
    .sort((a, b) => priority.indexOf(a.kind) - priority.indexOf(b.kind)
      || (Date.parse(a.since) || Infinity) - (Date.parse(b.since) || Infinity)
      || a.space.space_id.localeCompare(b.space.space_id));
  const affected = new Set(rows.map(i => i.space.space_id)).size;
  const incomplete = !current || !!progress || spaces.some(s => s.health?.complete !== true || s.healthStale);
  const live = confirm && rows.find(i => i.space.space_id === confirm.space_id && i.space.created_at === confirm.created_at && i.rebuild && !i.space.healthStale);
  async function rebuild() {
    if (!live || !current || sending.current) return;
    sending.current = true; restoreFocus.current = true;
    setConfirm(null); setBusy(live.space.space_id);
    setMessage('Rebuild requested. You can continue using Memory Operations.');
    try {
      const result = await request('access/actions', { parent_request_id: uuid4(), route: 'operator-archive-rebuild',
        request: { space_id: live.space.space_id, created_at: live.space.created_at } });
      if (alive.current) setMessage(result.status === 'completed' ? 'New index activated.' : 'Rebuild outcome unconfirmed. Check the current index state.');
    } catch (error) {
      if (alive.current) setMessage(error.refused ? error.message : 'Rebuild outcome unconfirmed. Check the current index state.');
    } finally {
      sending.current = false;
      if (alive.current) { restoreFocus.current = true; setBusy(null); refresh([live.space.space_id]); }
    }
  }
  const runningIds = JSON.stringify([...new Set([busy, ...rows.filter(i => i.kind === 'rebuilding')
    .map(i => i.space.space_id)].filter(Boolean))]);
  useEffect(() => {
    const ids = JSON.parse(runningIds);
    if (!ids.length) return;
    const timer = setInterval(() => refresh(ids), 15000);
    return () => clearInterval(timer);
  }, [runningIds, refresh]);
  return <div className="hm-memops-incidents" ref={section} role="region" aria-label="Current space health" tabIndex={-1}>
    {affected ? <Card headingLevel={2} title="Active incidents" action={<Lozenge status="warning">{affected} {affected === 1 ? 'space' : 'spaces'} affected</Lozenge>}>
      <ul>{(expanded ? rows : rows.slice(0, 3)).map(i => <li key={i.space.space_id + i.kind}>
        <span className="hm-identity-list"><strong>{i.space.space_id}</strong>{i.since && <small title={i.since}>{formatAge(i.since, now)}</small>}{i.space.healthStale && <small>Last known state · refresh due</small>}</span>
        <span className="hm-identity-list"><IncidentDetail incident={i} /></span>
        {i.rebuild && (!i.inspect_first || inspected === i.space.space_id + i.since) ? <Button size="sm" variant="secondary" disabled={!current || i.space.healthStale || !!busy} onClick={() => setConfirm(i.space)}>
          {busy === i.space.space_id ? 'Rebuilding…' : i.inspect_first ? 'Retry rebuild…' : 'Rebuild index…'}</Button>
          : <Button size="sm" variant="secondary" onClick={() => { setInspected(i.space.space_id + i.since); openSpace(i.space); }}>Inspect issue</Button>}
      </li>)}</ul>
      {rows.length > 3 && <Button variant="ghost" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? 'Show first 3 incidents' : `View all ${rows.length} incidents`}</Button>}
    </Card> : <p className="hm-identity-muted">{progress || (incomplete ? 'Space health is not fully verified.' : 'No active incidents.')}</p>}
    {affected > 0 && incomplete && <small>{progress || 'Some spaces could not be fully verified.'}</small>}
    {onRetry && <Button size="sm" variant="ghost" onClick={onRetry}>Refresh space health</Button>}
    {message && <p role="status">{message}</p>}
    <AlertDialog open={!!confirm} onOpenChange={value => { if (!value) setConfirm(null); }} title="Rebuild Memory Vault index?"
      description={confirm ? `Rebuild the archive search index for ${confirm.space_id}.` : ''}
      footer={<><AlertDialogClose>Cancel</AlertDialogClose><Button variant="primary" disabled={!current || !live || !!busy}
        onClick={() => { void rebuild(); }}>Rebuild index</Button></>} />
  </div>;
}
