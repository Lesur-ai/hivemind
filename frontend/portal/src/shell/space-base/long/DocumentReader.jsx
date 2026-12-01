import React, { useEffect, useMemo, useRef } from 'react';
import { Badge, Banner, Button, Collapsible, Dialog, DialogClose } from '@lesur-ai/hivemind-ui';
import { CONTENT_DISPLAY_LIMIT, formatBytes } from './documents-model.js';
import { Ago, DateTime, Loading, OriginBadge, StatusLozenge, Time } from './parts.jsx';
import { exploreGraph } from '../graph/SpaceGraph.jsx';

// The mock shows up to 16 learned entities, then how many more the view links.
const LEARNED_SHOWN = 16;
const plural = (count, word, words = `${word}s`) => `${count} ${count === 1 ? word : words}`;

function Markdown({ value }) {
  const ref = useRef(null);
  // The shared renderMarkdown() policy (Marked + DOMPurify, allow-listed tags, no
  // inline handlers or images). Without it the text is shown as plain text.
  const html = useMemo(() => (typeof globalThis.renderMarkdown === 'function' ? globalThis.renderMarkdown(value) : null), [value]);
  useEffect(() => {
    ref.current?.querySelectorAll('a[href]').forEach(link => { link.target = '_blank'; link.rel = 'noopener noreferrer'; });
  }, [html]);
  if (html === null) return <pre className="hm-ldocs-pre">{value}</pre>;
  return <div ref={ref} className="hm-markdown hm-ldocs-markdown" data-long-content="markdown" dangerouslySetInnerHTML={{ __html: html }} />;
}

function Content({ content }) {
  if (content.kind === 'binary') {
    return <div className="hm-ldocs-unsupported" data-long-content="binary">
      <p><strong>No preview for this file type.</strong></p>
      <p>{content.type ? `The server returned the original binary file (${content.type}), which cannot be shown as text here.`
        : 'The server returned the original binary file, which cannot be shown as text here.'} The document is indexed; only its preview is unavailable.</p>
      {content.note ? <p className="hm-ldocs-muted">{content.note}</p> : null}
    </div>;
  }
  if (content.kind === 'none') return <p className="hm-ldocs-muted" data-long-content="none">The server returned no text content for this document.</p>;
  return <>
    {content.truncated ? <p className="hm-ldocs-muted" role="status">
      {`Showing the first ${CONTENT_DISPLAY_LIMIT.toLocaleString('en-GB')} of ${content.length.toLocaleString('en-GB')} characters.`}</p> : null}
    {content.kind === 'markdown' ? <Markdown value={content.text} />
      : <pre className="hm-ldocs-pre" data-long-content="text">{content.text}</pre>}
    {content.note ? <p className="hm-ldocs-muted">{content.note}</p> : null}
  </>;
}

const viewSize = result => `${result.nodes}${result.total !== null ? ` of ${result.total}` : ''} nodes`;

/**
 * The mock's compact learned section (#1946): its heading with the graph controls, then only what
 * the bounded graph view proves. The read stays lazy; an absent link is never presented as
 * "nothing learned", and no entity is shown without an exact source link (#1568).
 */
function Evidence({ store, evidence, explore, quiet = false, onExplore }) {
  const result = evidence?.result;
  // Quiet (the LONG archive reader, Product Designer 2026-11-17): the same states in plain, calm words, without the
  // bounded-view caveats. It still never claims that nothing was learned (#1568).
  const calm = quiet && evidence && evidence.status !== 'loading' && result.kind !== 'denied';
  const calmText = !calm ? null : result.kind === 'unavailable' ? 'Entities are not available right now.'
    : result.kind === 'unlinked' || !result.entities.length ? 'No entities linked to this file yet.' : null;
  return <section className="hm-ldocs-section hm-ldocs-learned" aria-labelledby="hmLongLearned">
    <div className="hm-ldocs-learned-head">
      {/* Named for what it lists (Product Designer, 2026-11-17): the graph entities this file mentions. */}
      <h3 id="hmLongLearned">Entities in this file</h3>
      {!evidence ? <Button variant="secondary" size="sm" onClick={() => { void store.loadEvidence(); }}>Show entities</Button> : null}
      {explore}
      {/* Only a file with linked entities has something to show (#2702). */}
      {result?.kind === 'linked' && result.documentId && result.entities.length ? <Button variant="ghost" size="sm"
        onClick={() => onExplore({ documentId: result.documentId })}>Show this file in the graph</Button> : null}
    </div>
    {calmText ? <p className="hm-ldocs-muted" data-long-evidence={result.kind}>{calmText}</p>
      : !evidence ? null
      : evidence.status === 'loading' ? <Loading>Reading the graph view…</Loading>
      : result.kind === 'denied' ? <Banner status="warning" title="Graph access unavailable">Your access does not include the graph view of this space.</Banner>
      : result.kind === 'unavailable' ? <Banner status="information" title="Graph view unavailable">
        The graph view could not be read. This does not mean that nothing was learned from this document.</Banner>
      : result.kind === 'unlinked' ? <p className="hm-ldocs-muted" data-long-evidence="unlinked">
        {`The graph view does not link any entities to this document. It is bounded${result.total !== null ? ` (${viewSize(result)})` : ''}, so this is not proof that nothing was learned.`}</p>
      : <div className="hm-ldocs-stack" data-long-evidence="linked">
        {result.entities.length ? <ul className="hm-ldocs-chips" aria-label="Entities in this file">
          {/* Each entity opens the header graph on itself (Product Designer, 2026-11-17): a DS Badge button in the
              Portal's 44px pointer region. The graph finds it by label and type in its own view. */}
          {result.entities.slice(0, LEARNED_SHOWN).map(entity => <li key={entity.id}>
            <span className="hm-space-base-hit">
              <Badge color="teal" tooltip={`${entity.type} · ${plural(entity.mentions, 'mention')} · Show in graph`}
                onClick={() => onExplore({ label: entity.label, type: entity.type })}>
                {entity.label}<span className="hm-ldocs-sr">{`, ${entity.type}, ${plural(entity.mentions, 'mention')}, show in graph`}</span>
              </Badge>
            </span>
          </li>)}
          {result.linked > LEARNED_SHOWN ? <li className="hm-ldocs-muted">{`+${result.linked - LEARNED_SHOWN} more`}</li> : null}
        </ul> : <p>The graph view links this document to no entity.</p>}
        {result.bounded && !quiet ? <p className="hm-ldocs-muted">{`Bounded graph view (${viewSize(result)}): other entities may exist.`}</p> : null}
      </div>}
  </section>;
}

function Technical({ row, compact = false }) {
  const facts = [
    ['Source', row.source], ['Document ID', row.id], ['SHA-256', row.sha256], ['Content type', row.contentType], ['Last ingestion job', row.lastJob],
  ].filter(([, value]) => value);
  // In the compact head the trigger sits at the end of the facts line and the details unfold full width below
  // (Product Designer, 2026-11-17): the design system's detached layout makes them items of the head grid.
  return <Collapsible title="Technical details" {...(compact ? { indicator: 'end', size: 'sm', layout: 'detached' } : {})}>
    <dl className="hm-ldocs-facts">
      {facts.map(([label, value]) => <div key={label}><dt>{label}</dt><dd className="hm-ldocs-mono">{value}</dd></div>)}
      {row.ingestedAt ? <div><dt>Ingested</dt><dd><Time value={row.ingestedAt} /></dd></div> : null}
      {row.sourceModifiedAt ? <div><dt>Source modified</dt><dd><Time value={row.sourceModifiedAt} /></dd></div> : null}
    </dl>
  </Collapsible>;
}

export function DocumentBody({ store, state, snapshot, graphButton, quietEvidence = false, compactHead = false }) {
  const { reader } = state;
  const result = reader.result;
  if (reader.status === 'loading') return <Loading>Loading document…</Loading>;
  if (reader.status === 'denied') {
    return <Banner status="warning" title="Access to this document is unavailable">
      Your access no longer includes this document, or it was revoked. Nothing is shown from an earlier reading.</Banner>;
  }
  if (reader.status === 'not-found') {
    return <div className="hm-ldocs-stack">
      <Banner status="information" title="This document is no longer in the catalogue">
        It may have been replaced or removed since the list was read. This is not an access problem.</Banner>
      <div><Button variant="secondary" onClick={() => { store.close(); store.refresh().catch(() => {}); }}>Refresh the catalogue</Button></div>
    </div>;
  }
  if (reader.status !== 'ok') {
    return <div className="hm-ldocs-stack">
      <Banner status="danger" title="Could not read this document">
        {reader.status === 'mismatch' ? 'The server answered for a different document, so nothing is shown.' : null}</Banner>
      <div><Button variant="secondary" onClick={() => store.retryReader()}>Retry</Button></div>
    </div>;
  }
  const { row, content, partial, warnings } = result;
  return <div className="hm-ldocs-reader" data-long-reader={row.id}>
    {/* Compact head (LONG archive reader, Product Designer 2026-11-17): the title with its status on the right, then
        one line with the capture date and the index facts. The origin is implied by the tab. */}
    {compactHead ? <div className="hm-ldocs-reader-head is-compact">
      <h3>{row.filename}</h3><StatusLozenge status={row.status} />
      <p className="hm-ldocs-reader-meta">
        {row.capturedAt ? <><DateTime value={row.capturedAt} /><span aria-hidden="true">·</span></> : null}
        <span>Indexed <Ago value={row.ingestedAt} /></span><span aria-hidden="true">·</span><span>{formatBytes(row.sizeBytes)}</span>
        {row.chunkCount !== null ? <><span aria-hidden="true">·</span><span>{`${row.chunkCount} ${row.chunkCount === 1 ? 'chunk' : 'chunks'}`}</span></> : null}
      </p>
      {/* Technical details tucked under the facts line, not after the content (Product Designer, 2026-11-17). */}
      <Technical row={row} compact />
    </div> : <div className="hm-ldocs-reader-head">
      <div className="hm-ldocs-reader-origin"><OriginBadge origin={row.origin} /><StatusLozenge status={row.status} /></div>
      {row.origin.value === 'mid_archive' ? <p className="hm-ldocs-muted">Captured <Time value={row.capturedAt} /></p> : null}
      <p className="hm-ldocs-muted">{`Indexed `}<Ago value={row.ingestedAt} />{` · ${formatBytes(row.sizeBytes)}${row.chunkCount !== null ? ` · ${row.chunkCount} ${row.chunkCount === 1 ? 'chunk' : 'chunks'}` : ''}`}</p>
    </div>}
    {partial || warnings.length ? <Banner status="warning" title="Partial document response">
      {warnings.length ? warnings.map((message, index) => <span key={index} className="hm-ldocs-line">{message}</span>) : 'Some document data may be unavailable.'}</Banner> : null}
    <Evidence store={store} evidence={state.evidence} quiet={quietEvidence}
      onExplore={target => exploreGraph(snapshot.identity.spaceId, { memory: snapshot.route.tab === 'documents' ? 'documents' : 'vault', ...target })}
      explore={snapshot.route.tab === 'documents' && snapshot.sections.graph
      ? <Button ref={graphButton} variant="secondary" size="sm" onClick={() => {
        void snapshot.select('documents', null, null, undefined, true).catch(() => {});
      }}>Explore graph</Button> : null} />
    <section className="hm-ldocs-body" aria-label="Content">
      <Content content={content} />
    </section>
    {compactHead ? null : <Technical row={row} />}
  </div>;
}

export function DocumentReader({ store, state, snapshot }) {
  const reader = state.reader;
  const graphButton = useRef(null), returning = useRef(false);
  // The reader may stay suspended while the graph is open, but must not
  // survive leaving the Documents tab or the owning Space composition.
  useEffect(() => () => store.close(), [store]);
  if (reader && snapshot.route.graph) returning.current = true;
  useEffect(() => {
    if (!reader || snapshot.route.graph || !returning.current) return undefined;
    const frame = requestAnimationFrame(() => {
      if (graphButton.current?.isConnected) { returning.current = false; graphButton.current.focus(); }
    });
    return () => cancelAnimationFrame(frame);
  }, [reader, snapshot.route.graph]);
  const row = reader?.result?.row || reader?.row;
  // One provenance representation (#1946): the origin badge of the reader head, not a repeated description.
  return <Dialog open={!!reader && !snapshot.route.graph} onOpenChange={open => { if (!open && !snapshot.route.graph) store.close(); }} size="lg"
    title={row ? row.filename : 'Document'} closeLabel="Close document" footer={<DialogClose>Close</DialogClose>}>
    {reader ? <DocumentBody store={store} state={state} snapshot={snapshot} graphButton={graphButton} /> : null}
  </Dialog>;
}
