import React, { useEffect, useRef, useState } from 'react';
import { Banner, Button, Collapsible, Dialog, DialogClose } from '@lesur-ai/hivemind-ui';
import { canAct } from './activity-actions.js';
import { laneOperations } from './activity-data.js';
import { alertCatalogue, alertScope, alertWhen, arrangeAlerts, blockedCaptures, directLocal, permitted, readAlertSources, severityCounts } from './overview-data.js';
import { createOverviewActions } from './overview-actions.js';
import { createDismissalStore } from './alert-dismissal.js';
import { documentaryCount, vaultCount } from './documentary.js';
import { alertsPacing, liveOverviewReaders } from './live-data.js';
import { SpaceOverviewLive } from './SpaceLiveView.jsx';
import './overview.css';

const select = (snapshot, tab, tier) => { void snapshot.select(tab, tier).catch(() => {}); };
const identityKey = snapshot => `${snapshot.identity.sessionGeneration}:${snapshot.identity.epoch}:${snapshot.identity.spaceId}`;
function localStorageOrNull() { try { return window.localStorage; } catch { return null; } }

function Outcome({ value }) {
  if (!value) return null;
  return <div role="status"><Banner status={['queued', 'running', 'acknowledged'].includes(value.status) ? 'success' : 'warning'} title={value.status === 'partial' ? 'Some requests were not confirmed' : 'Request result'}>
    {value.status}. Requests are not automatically retried; acknowledgement does not mean processing succeeded.
    {value.errors ? <p>{value.errors} processing errors reported.</p> : null}
    {value.outcomes ? <ul>{value.outcomes.map(row => <li key={row.id}>{row.id}: {row.outcome}</li>)}</ul> : null}
  </Banner></div>;
}
function Confirmation({ confirmation, snapshot, close, complete }) {
  const [busy, setBusy] = useState(false);
  const receipt = snapshot.sections.overviewAlerts?.data;
  if (!confirmation || confirmation.receipt !== receipt || snapshot.busy) return null;
  if (!snapshot.actions.overviewCaptures?.enabled) return null;
  return <Dialog open title="Retry blocked MID captures" description={`Space ${snapshot.identity.spaceId}`} size="md" onOpenChange={open => { if (!open && !busy) close(); }}
    footer={<><DialogClose render={<Button variant="secondary" disabled={busy} />}>Cancel</DialogClose><Button variant="primary" disabled={busy} onClick={async () => { setBusy(true); const result = await snapshot.act('overviewCaptures', confirmation); complete(result); setBusy(false); }}>Confirm request</Button></>}>
    <div className="hm-overview-dialog"><p>Requests one retry per blocked capture shown below. Other captures outside this bounded page are not included.</p>
      <ul>{blockedCaptures(receipt.captures).map(c => <li key={c.preimage_id}>{c.preimage_id} · {c.pending_file_count} pending files</li>)}</ul>
    </div>
  </Dialog>;
}
function groupTitle(grouped) {
  const counts = severityCounts(grouped);
  const parts = [[counts.danger, 'critical'], [counts.warning, 'warning'], [counts.information, 'notice']].filter(([n]) => n).map(([n, word]) => `${n} ${word}`);
  return `${grouped.length} other space condition${grouped.length === 1 ? '' : 's'}: ${parts.join(', ')}`;
}
// One banner in the opening view of a phone (<= 600 px); the Space header and tabs must stay reachable however many conditions exist.
const NARROW = '(max-width:600px)';
function useNarrow() {
  const [narrow, setNarrow] = useState(() => matchMedia(NARROW).matches);
  useEffect(() => {
    const query = matchMedia(NARROW), update = () => setNarrow(query.matches);
    update(); query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);
  return narrow;
}
function Alerts({ snapshot, caller, state }) {
  const root = useRef(null), [store, setStore] = useState(null), [alerts, setAlerts] = useState([]), [, redraw] = useState(0);
  const [groupOpen, setGroupOpen] = useState(false), narrow = useNarrow();
  const section = snapshot.sections.overviewAlerts, data = section?.data;
  useEffect(() => {
    let current = true;
    void createDismissalStore({ instance: location.origin, caller: caller(), spaceId: snapshot.identity.spaceId, storage: localStorageOrNull() })
      .then(value => { if (current) setStore(value); });
    return () => { current = false; };
  }, []);
  useEffect(() => {
    let current = true;
    if (store) void store.identify(alertCatalogue(data, snapshot.identity.spaceId)).then(value => {
      if (!current) return;
      if (data && !data.errors.length && !data.graphAutomatic && !data.captures?.partial && !data.captures?.has_more && !data.failed?.partial
          && ['ready', 'partial'].includes(section.status)) store.reconcile(value.map(a => a.id));
      setAlerts(value);
    });
    return () => { current = false; };
  }, [store, data]);
  if (!snapshot.sections.metadata.data || snapshot.sections.metadata.status === 'unauthorized') return null;
  const hidden = alerts.filter(alert => store?.hidden(alert.id));
  // Conditions that concern this tab stay in place; the rest are grouped, never dropped (#1966).
  const { visible, grouped } = arrangeAlerts(alerts.filter(alert => !store?.hidden(alert.id)), snapshot.route, narrow ? 1 : Infinity);
  const ready = ['ready', 'partial'].includes(section?.status) && !snapshot.busy;
  const fresh = ready && !!data?.info;
  function action(alert) {
    if (alert.action === 'refresh') return <Button variant="secondary" size="sm" disabled={snapshot.busy} onClick={() => { void snapshot.refresh().catch(() => {}); }}>Refresh</Button>;
    if (['activity', 'documents', 'mesh'].includes(alert.action)) return <Button variant="secondary" size="sm" onClick={() => {
      if (alert.action === 'mesh') location.hash = `#/mesh/${encodeURIComponent(snapshot.identity.spaceId)}`;
      else if (alert.action === 'documents') void snapshot.select('activity', null, { source: 'documents', family: 'indexing', status: 'failed' }).catch(() => {});
      else select(snapshot, 'activity');
    }}>{alert.action === 'mesh' ? 'View Project Mesh' : alert.action === 'documents' ? 'Show failed documents' : 'View activity'}</Button>;
    const inspectCaptures = () => { void snapshot.select('activity', null, { family: 'capture' }).catch(() => {}); };
    if (alert.action === 'inspect-captures') return <Button variant="secondary" size="sm" onClick={inspectCaptures}>View pending captures</Button>;
    if (alert.action === 'captures' && permitted(caller(), 'manage')) return <div className="hm-overview-capture-actions">
      <Button variant="secondary" size="sm" onClick={inspectCaptures}>Inspect retained captures</Button>
      <Button variant="secondary" size="sm" disabled={!fresh || !blockedCaptures(data.captures).length || data.captures?.automation?.archive_enabled !== true}
        onClick={() => state.confirm({ receipt: data })}>Retry shown captures…</Button>
    </div>;
    const row = data?.activity.rows.find(row => row.id === alert.occurrence[0]);
    if (alert.action !== 'retry' || !directLocal(data?.info) || !canAct(caller(), row, 'retry')) return null;
    return <Button variant="secondary" size="sm" disabled={!fresh}
      onClick={() => { void snapshot.select('activity', null, { family: 'consolidation', job: row.id }).catch(() => {}); }}>Inspect consolidation</Button>;
  }
  // A grouped condition keeps its action and dismissal, and says what it concerns and since when.
  function renderAlert(alert, grouped = false) {
    const context = grouped ? [alertScope(alert) && `Concerns ${alertScope(alert)}`, alertWhen(alert)].filter(Boolean).join(' · ') : '';
    return <div key={alert.id} data-alert-kind={alert.kind}><Banner status={alert.severity} title={alert.title} actions={action(alert)} dismissLabel={`Dismiss ${alert.title}`}
      onDismiss={() => { store.dismiss(alert.id); redraw(n => n + 1); root.current?.focus(); }}>
      {alert.detail}{context ? <span className="hm-overview-alert-meta">{context}</span> : null}</Banner></div>;
  }
  return <section ref={root} tabIndex={-1} className="hm-overview-alerts" aria-label="Space alerts">
    {/* Notices here never toggle on a refresh over loaded conditions: the live Overview polls every few seconds. Grey
        information lines (LONG freshness, LONG not bound or not configured, partial condition coverage) are not shown
        here (#2240): their information lives in the Long and Activity tabs. */}
    {section?.status === 'loading' && !data ? <p role="status">Checking space conditions…</p> : null}
    {data?.errors?.length || ['stale', 'error', 'unauthorized'].includes(section?.status) ? <p className="hm-space-base-quiet" role="status">
      <span className="hm-space-base-stale-dot" aria-hidden="true" />
      <span><strong>Some space conditions are unavailable.</strong> {data?.errors?.length ? `${data.errors.join('. ')}. ` : ''}Missing reads do not establish a healthy space.</span></p> : null}
    {visible.map(alert => renderAlert(alert))}
    {grouped.length ? <Collapsible className="hm-overview-alert-group" title={groupTitle(grouped)} open={groupOpen} onOpenChange={setGroupOpen}>
      {grouped.map(alert => renderAlert(alert, true))}
    </Collapsible> : null}
    {hidden.length ? <div className="hm-overview-alerts-more"><Button variant="ghost" size="sm" onClick={() => { store.restore(); redraw(n => n + 1); root.current?.focus(); }}>{`Show ${hidden.length} dismissed`}</Button></div> : null}
    <Outcome value={state.outcome} />
    <Confirmation confirmation={state.confirmation} snapshot={snapshot} close={() => state.confirm(null)} complete={state.complete} />
  </section>;
}
/** Complete production composition. Dormant until explicitly chosen by SWITCH. */
export function overviewComposition(options, caller) {
  let latest = null, graphObservation = null;
  const actions = createOverviewActions({ identity: caller, latest: () => latest, captureRecovery: options?.captureRecovery });
  // This state owner survives tab switches and refresh publication. It is
  // scoped to this mount, never shared across sessions/spaces.
  function Common({ snapshot, content }) {
    const [confirmation, confirm] = useState(null), [outcome, setOutcome] = useState(null);
    const state = { confirmation, confirm, outcome, complete: result => { confirm(null); setOutcome(result); } };
    // Overview itself is mounted under Tabs; its confirmation is relayed by
    // a mount-local bridge so the common alert area owns the one dialog.
    useEffect(() => { options.bridge.current = state; return () => { options.bridge.current = null; }; });
    return content === 'alerts' ? <Alerts snapshot={snapshot} caller={caller} state={state} /> : null;
  }
  const bridge = { current: null };
  options = { ...options, bridge };
  return { readers: { ...liveOverviewReaders(), overviewAlerts: { tab: '*', automaticIntervalMs: alertsPacing, read: async context => {
    const data = await readAlertSources(context, graphObservation, latest);
    if (!context.automatic) graphObservation = data.graph;
    data.activity = { rows: laneOperations(data.info?.consolidation_queue, context.identity.spaceId) };
    latest = data; return data;
  } } }, actions,
  headerCounts: snapshot => ({ documents: documentaryCount(snapshot), vault: vaultCount(snapshot) }),
  // The Overview is the live view of the space; the Space header keeps the SHORT/MID/LONG/Documents inventory on every tab.
  slots: { alerts: snapshot => <Common key={identityKey(snapshot)} snapshot={snapshot} content="alerts" />,
    overview: snapshot => snapshot.route.tab === 'overview' ? <SpaceOverviewLive key={identityKey(snapshot)} snapshot={snapshot} identity={caller} /> : null } };
}
