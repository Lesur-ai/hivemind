import React, { useCallback, useEffect, useRef, useSyncExternalStore } from 'react';
import { Banner, Button, EmptyState, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@lesur-ai/hivemind-ui';
import { DocumentBody } from './DocumentReader.jsx';
import { DateTime, Loading } from './parts.jsx';
import { byCompaction, formatBytes } from './documents-model.js';
import { useShelfFill } from '../shelf.js';

function ArchiveList({ store, state, activate, selected }) {
  if (state.load === 'denied') return <Banner status="warning" title="Access to archives is unavailable" />;
  if (state.load === 'idle' || state.busy && !state.hasLoaded) return <Loading>Loading archives…</Loading>;
  if (state.load === 'waiting' || state.load === 'error') return <Banner status="danger" title="Could not load archives"
    actions={<Button variant="secondary" onClick={store.loadFirst}>Retry</Button>} />;
  return <div className="hm-ldocs-stack hm-archive-list" aria-busy={state.busy}>
    {state.load === 'stale' ? <Banner status="warning" title="Showing the last available archives"
      actions={<Button variant="secondary" onClick={store.loadFirst} disabled={state.busy}>Retry</Button>} /> : null}
    {state.partial ? <Banner status="warning" title="Partial archive list">Some archived files may be unavailable.</Banner> : null}
    {state.rows.length ? <Table aria-label="Archived files">
      <TableHeader><TableRow><TableHead>File</TableHead><TableHead align="end">Size</TableHead></TableRow></TableHeader>
      {byCompaction(state.rows).map(group => <TableBody key={group.key} data-archive-compaction={group.key}>
        <TableRow data-archive-group="">
          <TableHead colSpan={2} scope="rowgroup">
            <span className="hm-archive-group">Compaction{group.capturedAt ? <> · <DateTime value={group.capturedAt} /></> : null}
              <span className="hm-archive-group-count">{group.rows.length} {group.rows.length === 1 ? 'file' : 'files'}</span></span>
          </TableHead>
        </TableRow>
        {group.rows.map(row => <TableRow key={row.key} data-archive-key={row.id} selected={row.id === selected}
          aria-current={row.id === selected ? 'true' : undefined}
          onActivate={row.openable ? () => activate(row) : undefined}>
          <TableCell>{row.filename}</TableCell><TableCell align="end">{formatBytes(row.sizeBytes)}</TableCell>
        </TableRow>)}
      </TableBody>)}
    </Table> : !state.partial && <EmptyState headingLevel={3} title="No archived files yet" />}
    {state.more ? <div><Button variant="secondary" onClick={store.loadMore} disabled={state.busy}>Load more</Button></div> : null}
  </div>;
}

/**
 * The Memory Vault's archives, read in place (Product Designer, 2026-11-17): the list on the left, always
 * visible, and the selected archive readable on the right. The most recent archive opens on arrival.
 */
export function ArchiveShelf({ store, snapshot }) {
  store.attach(snapshot);
  const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);
  const reader = state.reader, opened = useRef(false);
  useEffect(() => { void store.loadFirst(); return () => store.reset(false); }, [store]);
  useEffect(() => {
    if (opened.current || reader || state.load !== 'ready') return;
    const first = state.rows.find(row => row.openable);
    if (first) { opened.current = true; store.open(first); }
  }, [store, reader, state.load, state.rows]);
  // Reading an archive shows what Hivemind learned from it straight away (Product Designer, 2026-11-17).
  useEffect(() => {
    if (reader?.status === 'ok' && !state.evidence) void store.loadEvidence();
  }, [store, reader?.id, reader?.status, state.evidence]);
  const shelf = useShelfFill(), root = useRef(null), lastFocus = useRef(null);
  const ref = useCallback(node => { root.current = node; shelf(node); }, [shelf]);
  // A retry, "Load more" or "Refresh the catalogue" disappears once it has done its work: focus then lands on the row it
  // served (the open archive's row, the first new row, or the first row), never on the page body (Dashboard gate 3.2).
  const remember = event => {
    lastFocus.current = { node: event.target, inList: !!event.target.closest('.hm-archive-shelf-list'), rows: state.rows.length };
  };
  useEffect(() => {
    const was = lastFocus.current, active = document.activeElement;
    if (!was || was.node.isConnected || !root.current || active && active !== document.body) return;
    const rows = [...root.current.querySelectorAll('[data-archive-key]')];
    const target = (!was.inList && root.current.querySelector('[data-archive-key][aria-current="true"]'))
      || (was.inList && rows[was.rows]) || rows[0];
    if (target) { lastFocus.current = null; target.focus(); }
  });
  const row = reader?.result?.row || reader?.row;
  return <section ref={ref} className="hm-archive-shelf" aria-label="Archives" onFocus={remember}>
    <div className="hm-archive-shelf-list">
      <ArchiveList store={store} state={state} selected={reader?.id} activate={next => { opened.current = true; store.open(next); }} />
    </div>
    <div className="hm-archive-shelf-reader" aria-live="polite">
      {reader ? <>
        {reader.status !== 'ok' ? <h3 className="hm-archive-shelf-title">{row.filename}</h3> : null}
        <DocumentBody store={store} state={state} snapshot={snapshot} quietEvidence compactHead />
      </> : state.hasLoaded && state.rows.length
        ? <p className="hm-archive-shelf-empty">Select an archive to read it.</p> : null}
    </div>
  </section>;
}
