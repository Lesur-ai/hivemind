import React, { useMemo } from 'react';
import { Banner, EmptyState, Spinner } from '@lesur-ai/hivemind-ui';
import { graphState } from './model.js';
import { GraphExplorer } from './GraphExplorer.jsx';
import { scopeName } from './questions.js';
import { askSpace } from './SpaceAsk.jsx';
import './knowledge.css';

const UNAVAILABLE = {
  unauthorized: 'Graph access unavailable', error: 'Could not read the graph',
  unbound: 'The graph connects after the first indexing.', unconfigured: 'This graph is not connected.',
  unreachable: 'This graph is unreachable.', unavailable: 'The graph projection is unavailable.',
};

/**
 * A corpus' relation explorer, in the current Space page. Questions are asked of the whole space from the header
 * (2026-11-17): "Ask about this concept" fills that question instead of a second form here.
 */
export function GraphKnowledge({ snapshot, corpus, vaultKind }) {
  const graph = useMemo(() => graphState(snapshot.sections.graph, snapshot.sections.metadata),
    [snapshot.sections.graph, snapshot.sections.metadata]);
  // A bounded, stale or partial zero cannot establish that the corpus is empty.
  const emptyCorpus = graph.kind === 'ready' && snapshot.sections.graph.status === 'ready'
    && !graph.partial && !graph.view.truncated && graph.documents === 0 && graph.view.nodes.length === 0;
  return <section className="hm-knowledge" data-knowledge-corpus={corpus}>
    <header className="hm-knowledge-header">
      <div className="hm-knowledge-heading">
        <h2>{corpus === 'mid_archive' ? 'Memory graph' : 'Document graph'}</h2>
        <p>{corpus === 'mid_archive' ? 'Past versions of your Memory Bank.' : 'Knowledge from indexed documents.'}</p>
      </div>
    </header>
    {emptyCorpus ? <EmptyState headingLevel={3}
      title={corpus === 'mid_archive' ? 'No historical captures yet' : 'No indexed documents yet'}
      description={corpus === 'mid_archive'
        ? 'Retained Memory Bank captures appear here after indexing.'
        : 'Add documents from the catalogue to make them searchable.'} />
      : snapshot.route.graph || (vaultKind && vaultKind !== 'ready') ? null
        : graph.kind === 'ready' && graph.view.nodes.length ? <GraphExplorer graph={graph.view} entities={graph.entities} relations={graph.relations}
          partial={graph.partial} stale={graph.stale} source={scopeName(corpus)} embedded
          onAsk={name => askSpace(snapshot.identity.spaceId, `What is related to ${name}?`)} />
          : graph.kind === 'loading' ? <p role="status"><Spinner decorative size="sm" /> Reading the graph…</p>
            : graph.kind === 'ready' ? <Banner status="warning" title="No nodes in this graph preview">
              {graph.stale ? 'The last available preview may be out of date.' : 'This preview does not establish that the corpus is empty.'}
            </Banner>
              : <Banner status="warning" title={UNAVAILABLE[graph.kind] || 'Graph unavailable'} />}
  </section>;
}
