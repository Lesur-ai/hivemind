import React, { useEffect, useRef, useState } from 'react';
import { Avatar, Badge, Banner, Button, ArrowLeftIcon, CopyIcon, Icon, Spinner, Tab, Tabs, TabsList, TabsPanel } from '@lesur-ai/hivemind-ui';
import { knownCount, MEMORY_TIERS } from './contracts.js';
import { MidReader } from './MidReader.jsx';
import { SpaceLiveLinks } from './SpaceLiveView.jsx';
import { SettingsBankTree } from './SettingsBankTree.jsx';
import { CreatedBy, SpaceAccess, normalizeCreatedBy } from '../space-primitives.jsx';
import './space-frame.css';

// Short, Mid and Long are the three Memory tiers shown as Space tabs of their own; the route keeps `memory` + tier.
const labels = { overview: 'Overview', short: 'Short', mid: 'Mid', long: 'Long', documents: 'Documents', activity: 'Activity', access: 'Access', settings: 'Settings' };
const frameTab = route => route.tab === 'memory' ? route.tier : route.tab;
const meshStates = new Set(['hivemind_healthy', 'hivemind_blocked', 'unsafe', 'resync_required']);
const count = value => knownCount(value) === null ? '—' : String(value);
const clock = at => Number.isFinite(at) ? new Date(at).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) : null;
const slot = (value, snapshot, context) => typeof value === 'function' ? value(snapshot, context) : value ?? null;
function stamp(value) {
  const date = typeof value === 'string' ? new Date(value) : null;
  return date && Number.isFinite(date.getTime()) ? date.toLocaleDateString('en-GB', { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' }) : '—';
}

// One copy-feedback lifetime per frame identity. The controller owns clipboard
// access and rejects completions after its mount/session/revision changes.
function CopySpaceId({ snapshot }) {
  const [done, setDone] = useState(false);
  const lifetime = useRef(null);
  useEffect(() => {
    const current = { timer: null };
    lifetime.current = current;
    return () => { clearTimeout(current.timer); lifetime.current = null; };
  }, []);
  const copy = async () => {
    const current = lifetime.current;
    clearTimeout(current?.timer);
    setDone(false);
    const result = await snapshot.act('copy');
    if (result?.status !== 'ok' || !current || lifetime.current !== current) return;
    setDone(true);
    current.timer = setTimeout(() => setDone(false), 1500);
  };
  return <span className="hm-space-base-hit">
    <Button size="icon-sm" variant="ghost" aria-label={done ? 'Copied' : `Copy ${snapshot.identity.spaceId}`}
      title={done ? 'Copied' : 'Copy space ID'} disabled={!snapshot.actions.copy?.enabled}
      onClick={() => { void copy(); }}><Icon icon={CopyIcon} /></Button>
    <span className="hm-space-base-copy-status" role="status">{done ? 'Copied' : ''}</span>
  </span>;
}

/** Production frame. Slots are owned by child tickets; it performs no reads. */
export function SpaceFrame({ snapshot, slots = {}, headerCounts, settingsTree = false, browserSession = false }) {
  const [focusBankTree, setFocusBankTree] = useState(false);
  const tabsBox = useRef(null);
  const { identity, route, sections } = snapshot;
  // Access (#2122) is a section only where the composition supplies it.
  const previousTab = useRef(route.tab);
  const metadata = sections.metadata;
  const info = metadata.data;
  const available = !!info && metadata.status !== 'unauthorized';
  const title = (available && info.display_name) || identity.spaceId;
  const counted = available ? headerCounts?.(snapshot) : null;
  const current = frameTab(route);
  // Access is offered only when its slot is composed (#2122).
  const tabs = ['overview', ...MEMORY_TIERS, 'documents', 'activity', ...(slots.access !== undefined ? ['access'] : []), 'settings'];
  // Seven or eight section labels do not fit a phone or a narrow desktop frame: the strip scrolls, so the selected tab is brought
  // into view by moving the strip itself (never the page, which scrollIntoView could also move). Whichever of the
  // frame box and the design-system tab list overflows is the one that scrolls.
  useEffect(() => {
    const frame = tabsBox.current, list = frame?.querySelector('[role="tablist"]');
    const box = list && list.scrollWidth > list.clientWidth ? list : frame, tab = box?.querySelector('[role="tab"][aria-selected="true"]');
    if (!box || !tab) return;
    const at = tab.getBoundingClientRect(), view = box.getBoundingClientRect();
    if (at.left < view.left) box.scrollLeft = Math.max(0, box.scrollLeft - (view.left - at.left) - 8);
    else if (at.right > view.right) box.scrollLeft += at.right - view.right + 8;
  }, [current]);
  useEffect(() => {
    if ((previousTab.current === 'settings' && route.tab !== 'settings') || !available) {
      setFocusBankTree(false);
    }
    previousTab.current = route.tab;
  }, [available, route.tab]);
  const description = <p className="hm-space-base-description">{available ? (typeof info.description === 'string' && info.description.trim() ? info.description : 'No description') : null}</p>;
  // The header is the same on every tab: SHORT, MID, LONG and Documents, ownership and the graph preview.
  // LONG is the Memory Vault (MID archives); Documents is a separate corpus with its own graph (#1693).
  const counts = <>
    <div><dt>Live notes</dt><dd><Badge color="blue">SHORT</Badge><strong>{count(available ? info.live?.notes_count : null)}</strong></dd></div>
    <div><dt>Bank files</dt><dd><Badge color="purple">MID</Badge><strong>{count(available ? info.bank?.files_count : null)}</strong></dd></div>
    <div><dt>Memory vault</dt><dd><Badge color="teal">LONG</Badge><strong>{count(counted?.vault)}</strong></dd></div>
    <div><dt>Documents</dt><dd><Badge color="orange">DOCS</Badge><strong>{count(counted?.documents)}</strong></dd></div>
  </>;
  // Personal ownership and provisioning origin are separate facts.
  const owner = available && info.kind === 'personal' && typeof info.owner === 'string' && info.owner.trim() ? info.owner : null;
  const createdBy = available ? normalizeCreatedBy(info.created_by) : null;
  const ownership = <>
    {owner ? <div><dt>Owner</dt><dd className="hm-space-base-owner"><Avatar name={owner} size="sm" decorative />{owner}</dd></div> : null}
    {createdBy ? <div><dt>Created by</dt><dd className="hm-space-base-owner"><CreatedBy value={createdBy} /></dd></div> : null}
    <div><dt>Created</dt><dd>{available ? stamp(info.created_at) : '—'}</dd></div>
  </>;
  const graph = <div className="hm-space-base-graph" role="group" aria-label="Space graph">{slot(slots.graph, snapshot)}</div>;
  return <div className="hm-space-base" data-space-base={identity.spaceId} data-read-status={metadata.status}>
    {slot(slots.alerts, snapshot)}
    <Tabs value={current} onValueChange={tab => {
      void (MEMORY_TIERS.includes(tab) ? snapshot.select('memory', tab) : snapshot.select(tab)).catch(() => {});
    }}>
      <header className="hm-space-base-header">
        <div className="hm-space-base-identity">
          {/* On a phone the Back row also carries "Ask this space", right-aligned (#2701 D1, comment 6965956334). */}
          <div className="hm-space-base-backrow">
            <span className="hm-space-base-hit hm-space-base-back"><Button variant="ghost" size="sm"
              disabled={!snapshot.actions.back?.enabled} onClick={() => { void snapshot.act('back'); }}><Icon icon={ArrowLeftIcon} />Back</Button></span>
            {slot(slots.ask, snapshot, { place: 'back' })}
          </div>
          <div className="hm-space-base-hero">
            <Avatar name={title} size="xl" decorative />
            <div className="hm-space-base-heading">
              <div className="hm-space-base-title">
                {/* Focusable by script only: where focus goes when the Ask palette closes on lost access (#2701 D2). */}
                <h1 tabIndex={-1}>{title}</h1>
                <CopySpaceId key={`${identity.sessionGeneration}:${identity.epoch}:${identity.spaceId}`} snapshot={snapshot} />
                {available && <SpaceLiveLinks spaceId={identity.spaceId} />}
                {/* A failed refresh over loaded values is a quiet status beside the title, never a banner: the page
                    keeps its last values, says from when, and clears itself on the next successful refresh. */}
                {metadata.status === 'stale' && info ? <span className="hm-space-base-stale" role="status">
                  <span className="hm-space-base-stale-dot" aria-hidden="true" />
                  Refresh failed{clock(metadata.updatedAt) ? ` · values from ${clock(metadata.updatedAt)}` : ''}</span> : null}
                {available && meshStates.has(info.hive_status_label)
                  ? <Badge color="purple">Shared · Project Mesh</Badge> : null}
                {/* The rights last read stay in place during a refresh and after a failed one (#2240), so "Read only" never flashes. */}
                {browserSession && metadata.status !== 'unauthorized'
                  ? <SpaceAccess actions={info?.space_id === identity.spaceId ? info.session_actions : undefined} /> : null}
              </div>
              {description}
            </div>
          </div>
          {/* The space question sits above the counts, at their width (Product Designer, 2026-11-17). */}
          <div className="hm-space-base-summary">
            {slot(slots.ask, snapshot)}
            <dl className="hm-space-base-properties" data-space-counts>{counts}{ownership}</dl>
          </div>
        </div>
        {/* Tabs precede the graph in the DOM: the single-column layout shows them right under the identity (#1966),
            and on desktop the grid areas keep them under the identity beside the graph, so focus order follows the picture. */}
        <div className="hm-space-base-tabs" ref={tabsBox}><TabsList aria-label="Space sections">
          {tabs.map(tab => <Tab key={tab} value={tab}>{labels[tab]}</Tab>)}
        </TabsList></div>
        {graph}
      </header>
      <div className="hm-space-base-body">
        {/* Only a first read announces itself: a refresh over loaded values stays silent, so the page never shifts. */}
        {metadata.status === 'loading' && !info ? <div role="status" className="hm-space-base-status"><Spinner /> Updating space…</div> : null}
        {/* The banner stays for refused access and for a page with nothing to show. */}
        {['error', 'unauthorized'].includes(metadata.status) || (metadata.status === 'stale' && !info) ? <Banner status={metadata.status === 'unauthorized' ? 'warning' : 'danger'}
          title={metadata.status === 'unauthorized' ? 'Space access unavailable' : 'Could not load space'}>
          Try refreshing or check your access.
        </Banner> : null}
        {/* A metadata refusal never leaves a child slot visible. It is not a
            substitute for the server checks on each child tool call. */}
        {tabs.map(value => {
          const tab = MEMORY_TIERS.includes(value) ? 'memory' : value;
          // The three tier tabs share the one Memory slot: only the selected tier hosts it.
          if (tab === 'memory' && value !== current) return <TabsPanel key={value} value={value}>{null}</TabsPanel>;
          return <TabsPanel key={value} value={value}>
            {available ? <>
              {slot(slots[tab], snapshot, tab === 'memory' ? { onSeeFilesTree: () => {
                setFocusBankTree(true);
                void snapshot.select('settings').catch(() => {});
              } } : tab === 'settings' ? { focusBankTree, onTreeFocused: () => setFocusBankTree(false) } : undefined)}
              {tab === 'memory' && route.tier === 'mid' && sections.bank
                ? <MidReader section={sections.bank} snapshot={snapshot} /> : null}
              {tab === 'settings' && sections.settingsBank && !settingsTree ? <SettingsBankTree section={sections.settingsBank}
                focusTree={focusBankTree} onFocused={() => setFocusBankTree(false)}
                onRetry={() => { void snapshot.refresh().catch(() => {}); }} /> : null}
            </> : null}
          </TabsPanel>;
        })}
      </div>
    </Tabs>
  </div>;
}
