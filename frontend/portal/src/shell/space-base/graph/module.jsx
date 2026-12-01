import React from 'react';
import { FRAME_SCOPE } from '../contracts.js';
import { DOCUMENTS_READER, GRAPH_READER, VAULT_READER, graphAuto, graphSource } from './model.js';
import { SpaceGraph } from './SpaceGraph.jsx';
import { SpaceAsk, SpaceAskButton } from './SpaceAsk.jsx';
import { askGraphs } from './questions.js';

/**
 * Space graph module (#1512), `composition.modules: ['graph']`. One frame reader:
 * the existing scoped graph_status read with its server-bounded, sanitised
 * graph_view. The header slot and the explorer read nothing themselves.
 * `source`/`auto` tell the controller which memory this read addresses (#1693): the
 * Documents tab the documentary graph, LONG the Memory Vault, any other tab the Vault
 * unless the Overview's documentary status shows documents. The `archive` argument is
 * the existing read-only way to address the Vault.
 * It supplies no headerCounts: the LONG module (#1517) owns the registry's
 * single header count. `documentCount` (model.js) adapts this read for a
 * composition that chooses the graph's count instead.
 */
export function spaceGraphModule({ readerOpen = () => false, session = () => null } = {}) {
  return Object.freeze({
    actions: { graphQuestion: { run: askGraphs } },
    // `held` (#2717): the three header graph reads keep their answer, so a tab switch that only changes which of them is
    // routed shows what the header already holds instead of reading it again; a refresh or other arguments read.
    readers: { [GRAPH_READER]: { tab: FRAME_SCOPE, held: true, source: graphSource, auto: graphAuto, read: context => context.call('graph_status', {
      include_graph: true, ...(context.graphArchive ? { archive: true } : {}),
    }) },
    // The header's two graphs: fixed memories, read with the same arguments as the policy read so a refresh shares it.
    [VAULT_READER]: { tab: FRAME_SCOPE, held: true, read: context => context.call('graph_status', { include_graph: true, archive: true }) },
    [DOCUMENTS_READER]: { tab: FRAME_SCOPE, held: true, read: context => context.call('graph_status', { include_graph: true }) } },
    slots: {
      graph: snapshot => <SpaceGraph snapshot={snapshot} returnToReader={snapshot.route.tab === 'documents' && readerOpen()} />,
      // A question is asked of the whole space, on every tab: it lives in the header (Product Designer, 2026-11-17).
      // On a phone the Back row carries its icon button instead of the field (#2701 D1).
      ask: (snapshot, context) => !snapshot.actions.graphQuestion ? null
        : context?.place === 'back' ? <SpaceAskButton snapshot={snapshot} /> : <SpaceAsk snapshot={snapshot} session={session} />,
    },
  });
}
