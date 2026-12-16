import React from 'react';
import { Banner, EmptyState, Spinner } from '@lesur-ai/hivemind-ui';
import { knownCount } from '../contracts.js';
import { GRAPH_READER } from '../graph/model.js';
import { longBinding } from '../documentary.js';
import { ArchiveReindex, CaptureSummary, SendToLong } from './LongStatus.jsx';
import { OntologyView, ontologyCorpusCount } from '../OntologyView.jsx';

/**
 * Which state of the long-memory (Memory Vault) read to draw. Display only. The Vault is told
 * apart from LONG itself: a Vault that does not exist yet is `none`; a LONG that is not bound or
 * not connected is its own state, read from the documentary status the Overview already performs.
 */
export function vaultState(snapshot) {
  const section = snapshot.sections[GRAPH_READER], metadata = snapshot.sections.metadata;
  if (metadata?.status === 'unauthorized' || section?.status === 'unauthorized') return { kind: 'unauthorized' };
  const data = snapshot.graphArchive && ['ready', 'partial', 'stale', 'loading'].includes(section?.status) ? section.data : null;
  if (!data) return { kind: section?.status === 'error' ? 'error' : 'loading' };
  const stale = section.status === 'stale', partial = section.status === 'partial' || data.status === 'partial';
  if (data.connected === false) {
    const binding = longBinding(snapshot);
    return { kind: binding === 'unbound' ? 'unbound' : binding === 'unconfigured' ? 'unconfigured' : 'none', stale };
  }
  if (data.reachable === false) return { kind: 'unavailable', stale };
  const stats = data.graph_stats || {};
  return { kind: 'ready', stale, partial, documents: knownCount(stats.document_count),
    entities: knownCount(stats.entity_count), relations: knownCount(stats.relation_count) };
}

/** The LONG tier of the Memory tab: the long-memory graph's counts and states. It reads nothing itself. */
export function LongMemory({ snapshot, lead, renderArchives }) {
  const state = vaultState(snapshot);
  return <div className="hm-lmem" data-lmem-state={state.kind}>
    {lead ? <div className="hm-space-toolbar">{lead}<span className="hm-space-grow" /></div> : null}
    {/* The ontology as one stripe on top, like the Documents tab; its details stay one click away (Product Designer, 2026-11-17). */}
    {state.kind !== 'unauthorized' ? <div className="hm-long-ontology hm-lmem-stripe">
      <div data-ontology-context="mid_archive"><OntologyView compact drawer snapshot={snapshot} archive
        indexed={ontologyCorpusCount(snapshot, true)} section={snapshot.sections.longVaultOntology} /></div>
    </div> : null}
    <div className="hm-lmem-body">
        {/* #3511: while the index needs rebuilding, captures stay on hold. The action leads the alerts, above the archives. */}
        <ArchiveReindex snapshot={snapshot} section={snapshot.sections[GRAPH_READER]} />
        {state.kind === 'loading' ? <div className="hm-lmem-loading" role="status"><Spinner label="Loading" /> Reading the Memory Vault…</div> : null}
        {state.kind === 'unauthorized' ? <EmptyState headingLevel={2} title="Memory Vault unavailable"
          description="Your access does not include this space's LONG memory, or it was revoked. Nothing is shown from an earlier reading." /> : null}
        {state.kind === 'error' ? <Banner status="danger" title="Could not read the Memory Vault">The status read did not answer. Nothing is shown as empty.</Banner> : null}
        {state.kind === 'none' && !state.stale ? <EmptyState headingLevel={2} title="No Memory Vault yet"
          description="The first retained MID capture creates it. Documents you ingest are listed in the Documents tab." /> : null}
        {state.kind === 'unbound' && !state.stale ? <EmptyState headingLevel={2} title="No long-memory graph yet"
          description="The long-memory graph is generated automatically at the first MID memory compaction. You can already start ingesting documents." /> : null}
        {state.kind === 'unconfigured' && !state.stale ? <EmptyState headingLevel={2} title="LONG is not connected"
          description="LONG memory is not connected for this space." /> : null}
        {state.kind === 'unavailable' ? <Banner status="warning" title="Memory Vault unavailable">LONG is unreachable, so the Memory Vault cannot be read now.</Banner> : null}
        {state.stale ? <Banner status="warning" title="Showing the last known Memory Vault">The latest read failed, so the graph inventory and capture status may be out of date.</Banner> : null}
        {state.partial ? <Banner status="warning" title="Partial Memory Vault">Some information is unavailable. Reported totals in the graph details are lower bounds.</Banner> : null}
        <CaptureSummary snapshot={snapshot} alerts />
    </div>
    {/* The archives are what a person comes here to read: listed and open in place, not behind a button; the
        question belongs to the whole space, in the header (Product Designer, 2026-11-17). */}
    {state.kind === 'ready' && !snapshot.route.graph ? renderArchives?.(snapshot) : null}
    <div className="hm-lmem-sections">
      <SendToLong snapshot={snapshot} />
    </div>
  </div>;
}
