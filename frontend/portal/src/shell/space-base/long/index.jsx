import React, { useEffect, useState, useSyncExternalStore } from 'react';
import { SegmentedControl, SegmentedControlItem, SegmentedControlList, SegmentedControlPanel } from '@lesur-ai/hivemind-ui';
import { GraphKnowledge } from '../graph/GraphKnowledge.jsx';
import { LongDocuments } from './LongDocuments.jsx';
import { LongMemory } from './LongMemory.jsx';
import { ArchiveShelf } from './ArchiveBrowser.jsx';
import { DocumentsStatus } from './LongStatus.jsx';
import { createLongDocuments } from './documents-store.js';
import { createArchiveReindex } from './job-actions.js';
import './long-memory.css';
import { ontologyReader } from '../settings-data.js';
import { OntologyView } from '../OntologyView.jsx';

export { createLongDocuments, LongDocuments, LongMemory };

/**
 * The Documents tab (#1693): the LONG document catalogue, reader and actions, with the documentary
 * status beside them (#1871). Create the panel once per store: its identity must stay stable.
 */
export const documentsTab = store => function DocumentsTab({ snapshot }) {
  const [view, setView] = useState('catalogue');
  const focusPending = useSyncExternalStore(store.subscribe, () => store.getState().focusPending);
  useEffect(() => {
    // Activity and alert links target the catalogue even when its graph is open.
    if (focusPending) setView('catalogue');
  }, [focusPending]);
  return <div className="hm-space-memory" data-documents-tab="">
    <SegmentedControl value={view} onValueChange={setView} className="hm-space-document-views">
      <div className="hm-space-toolbar">
        <SegmentedControlList size="sm" aria-label="Document views">
          <SegmentedControlItem value="catalogue">Catalogue</SegmentedControlItem>
          <SegmentedControlItem value="graph">Document graph</SegmentedControlItem>
        </SegmentedControlList>
      </div>
      <SegmentedControlPanel value="catalogue">
        <div className="hm-space-document-catalogue">
          <DocumentsStatus snapshot={snapshot} />
          {/* #1946: one line, so the catalogue toolbar and table follow the status as in the mock. */}
          <div className="hm-long-ontology" data-ontology-context="document"><OntologyView compact drawer snapshot={snapshot} section={snapshot.sections.longDocumentOntology} /></div>
          <LongDocuments snapshot={snapshot} store={store} />
        </div>
      </SegmentedControlPanel>
      <SegmentedControlPanel value="graph"><GraphKnowledge snapshot={snapshot} corpus="document" /></SegmentedControlPanel>
    </SegmentedControl>
  </div>;
};

/**
 * Production module of the closed registry (`composition.modules: ['long']`): one store per
 * Space mount. It owns two surfaces (#1693): the Documents tab (catalogue, reader, actions) and
 * the LONG tier of Memory, which shows the long-memory graph's counts and states (Memory Vault).
 * `longShowDocuments` is the entry point of alerts ("Show documents"): it sets
 * the server criteria, e.g. `act('longShowDocuments', {status: 'failed'})` (it binds the session
 * first, so criteria set before the module was rendered survive), and the caller
 * then selects the Documents tab. The route is never rewritten by the module.
 */
export function longModule({ onStore } = {}) {
  const store = createLongDocuments();
  const archives = createLongDocuments({ origin: 'mid_archive' });
  const renderArchives = snapshot => <ArchiveShelf store={archives} snapshot={snapshot} />;
  onStore?.(store);
  const Documents = documentsTab(store);
  return {
    readers: { ...store.readers, ...archives.readers,
      longVaultOntology: { ...ontologyReader('mid_archive'), tab: 'memory', when: route => route.tier === 'long' },
      longDocumentOntology: { ...ontologyReader('document'), tab: 'documents' },
    },
    actions: { ...store.actions, ...archives.actions, archiveReindex: createArchiveReindex() },
    memoryTiers: { long: props => <LongMemory {...props} renderArchives={renderArchives} /> },
    slots: { documents: snapshot => <Documents snapshot={snapshot} /> },
    headerCounts: store.headerCounts,
  };
}
