import React from 'react';
import { Button, EmptyState } from '@lesur-ai/hivemind-ui';
import { MEMORY_TIERS } from './contracts.js';
import { ShortNotes } from './ShortNotes.jsx';
import { TIER_SEGMENTS, consolidationAction, createShortReader, createShortStore } from './short.js';
import './memory.css';

function Unavailable({ snapshot, lead }) {
  const name = TIER_SEGMENTS.find(segment => segment.value === snapshot.route.tier)?.name;
  return <div className="hm-space-short">
    {lead ? <div className="hm-space-toolbar">{lead}</div> : null}
    <EmptyState headingLevel={3} title={`${name} isn’t available here yet`} description="This layer is delivered by its own module." />
  </div>;
}

function ago(value, now = Date.now()) {
  const at = value ? Date.parse(value) : NaN;
  if (!Number.isFinite(at)) return 'time not recorded';
  const minutes = Math.round((now - at) / 60000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} days ago`;
}

function MemoryTab({ snapshot, store, identity, tiers, onSeeFilesTree }) {
  // Short, Mid and Long are Space tabs of their own: the panels need no layer switch.
  const lead = null;
  const Panel = tiers[snapshot.route.tier];
  // MID is hosted by SpaceFrame because its scoped bank reader and Settings
  // tree belong to the MID module. Do not show the SHORT module's
  // unavailable-tier message above that reader.
  if (!Panel && snapshot.route.tier === 'mid' && snapshot.sections.bank) {
    const files = snapshot.sections.bank.data?.files || [];
    const info = snapshot.sections.metadata.data || {};
    return <div className="hm-space-memory" data-memory-tier="mid">
      <div className="hm-space-toolbar">
        <span className="hm-space-grow" />
        {files.length ? <span className="hm-space-short-muted" role="status">
          {`${files.length} ${files.length === 1 ? 'file' : 'files'} · ${info.consolidation_count ?? 0} consolidations · Last SHORT → MID · ${ago(info.last_consolidation)}`}
        </span> : null}
        {onSeeFilesTree ? <Button variant="secondary" size="sm" onClick={onSeeFilesTree}>See files tree</Button> : null}
      </div>
    </div>;
  }
  return <div className="hm-space-memory" data-memory-tier={snapshot.route.tier}>
    {Panel ? <Panel snapshot={snapshot} lead={lead} store={store} identity={identity} /> : <Unavailable snapshot={snapshot} lead={lead} />}
  </div>;
}

/**
 * Memory composition for one Space mount: the SHORT reader and its guarded
 * consolidation action, plus the Memory slot. `tiers` lets the MID and LONG
 * modules take their own segment; an absent tier is stated, never faked.
 * @param {{identity: () => object, tiers?: Object<string, Function>}} options
 */
export function createMemoryComposition({ identity, tiers = {} }) {
  if (typeof identity !== 'function') throw new TypeError('Invalid Memory identity');
  for (const [tier, panel] of Object.entries(tiers)) {
    if (!MEMORY_TIERS.includes(tier) || typeof panel !== 'function') throw new TypeError('Invalid Memory tier');
  }
  const store = createShortStore();
  const panels = Object.freeze({ short: ShortNotes, ...tiers });
  return Object.freeze({
    readers: Object.freeze({ short: createShortReader(store) }),
    actions: Object.freeze({ consolidate: consolidationAction(identity) }),
    // The frame evaluates every tab's slot; only the Memory route has a tier.
    slots: Object.freeze({ memory: (snapshot, context) => snapshot.route.tab === 'memory'
      ? <MemoryTab snapshot={snapshot} store={store} identity={identity} tiers={panels} onSeeFilesTree={context?.onSeeFilesTree} /> : null }),
  });
}
