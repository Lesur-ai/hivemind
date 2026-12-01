import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Badge, Button, Dialog, DialogClose, EmptyState, Input, ToggleGroup, ToggleGroupItem } from '@lesur-ai/hivemind-ui';
import { edgePath, isDocument, kindOf, nodeDetails, placeExplorerLabels, relationLabel, searchNodes, selectedCaption, topEntities } from './model.js';
import { layout2d } from './layout.js';
import { count, MeshDefs, useBoxSize } from './shared.jsx';

// Reference label size, with a floor so labels stay readable on narrow screens.
const LABEL = 13, MIN_LABEL = 12;
const FIT = Object.freeze({ x: 0, y: 0, k: 1 });
const clampZoom = k => Math.min(6, Math.max(0.5, k));
const Hit = ({ children }) => <span className="hm-space-graph-hit">{children}</span>;

function Related({ list, empty, onSelect, direction }) {
  if (!list.length) return <p className="hm-space-graph-muted">{empty}</p>;
  return <ul className="hm-space-graph-list hm-space-graph-relations">{list.map((item, index) => <li key={index}>{item.other
    ? <button type="button" onClick={() => onSelect(item.other.id)}>
      <span className="hm-space-graph-muted">{direction && <b aria-hidden="true">{direction} </b>}{relationLabel(item.type)}</span><span>{item.other.label}</span></button>
    : <span className="hm-space-graph-muted">Neighbor not in this snapshot</span>}</li>)}</ul>;
}

function NodeList({ nodes, onSelect }) {
  return <ul className="hm-space-graph-list">{nodes.map(node => <li key={node.id}>
    <button type="button" onClick={() => onSelect(node.id)}><span>{node.label}</span>
      <span className="hm-space-graph-muted">{kindOf(node)}</span></button></li>)}</ul>;
}

/**
 * Large 2D explorer over the received snapshot only: search, selection with
 * relations and documents, keyboard pan/zoom, readable fixed-size labels.
 */
export function GraphExplorer({ graph: corpus, entities, relations, partial, stale, onClose, source = 'Space documents', closeLabel = 'Close', embedded = false, initialNode = null, onAsk, questionPanel }) {
  const uid = `hmSpaceGraph${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const [canvas, box, canvasNode] = useBoxSize({ W: 900, H: 520 });
  const [fullscreen, setFullscreen] = useState(false);
  const [dialogOpen, setDialogOpen] = useState(false);
  const closing = useRef(false);
  const finishClose = useRef(onClose);
  finishClose.current = onClose;
  const fullscreenButton = useRef(null);
  // The DS owns the exit transition. Only release the explorer once its
  // content leaves the DOM; an access refusal still unmounts it immediately.
  const contentRef = useCallback(element => {
    if (!element && closing.current) finishClose.current();
  }, []);
  useEffect(() => { if (!embedded) setDialogOpen(true); }, [embedded]);
  useEffect(() => {
    if (!fullscreen) return undefined;
    const exit = event => {
      const popup = fullscreenButton.current?.closest('[data-slot="dialog-popup"]');
      if (event.key !== 'Escape' || !popup?.contains(event.target)) return;
      event.preventDefault();
      event.stopPropagation();
      setFullscreen(false);
      fullscreenButton.current?.focus();
    };
    window.addEventListener('keydown', exit, true);
    return () => window.removeEventListener('keydown', exit, true);
  }, [fullscreen]);
  const [answerGraph, setAnswerGraph] = useState(null);
  const graph = answerGraph || corpus;
  const previous = useRef(null);
  const restoredHistory = useRef(null);
  const [mode, setMode] = useState('connected');
  const [view, setView] = useState(FIT);
  const [history, setHistory] = useState([]);
  const [query, setQuery] = useState('');
  const [neighborhood, setNeighborhood] = useState(false);
  const [shown, setShown] = useState(graph);
  const drag = useRef(null);
  const heading = useRef(null);
  const searchInput = useRef(null);
  function showAnswer(next) {
    if (next === answerGraph) return;
    if (next) {
      if (!answerGraph) previous.current = { corpus, mode, view, history, query, neighborhood };
      setView(FIT); setHistory([]); setMode('all'); setQuery(''); setNeighborhood(false);
    } else {
      const saved = previous.current;
      const same = saved?.corpus === corpus;
      restoredHistory.current = same ? saved.history : [];
      setHistory(restoredHistory.current);
      setView(same ? saved.view : FIT); setMode(saved?.mode || 'connected');
      setQuery(same ? saved.query : ''); setNeighborhood(same && saved.neighborhood);
      previous.current = null;
    }
    setShown(next || corpus);
    setAnswerGraph(next);
  }
  if (shown !== graph) {
    // graph_status renumbers its synthetic IDs on every answer and even
    // same-named documents are distinct: a new snapshot clears the selection.
    setShown(graph);
    setHistory([]);
  }
  const layout = useMemo(() => layout2d(graph, mode === 'all'
    ? { entities: Infinity, documents: Infinity, hubs: 10, isolated: true } : { entities: 120, documents: 40, hubs: 10 }), [graph, mode]);
  const selected = history[history.length - 1] || null;
  const details = useMemo(() => selected ? nodeDetails(graph, selected) : null, [graph, selected]);
  const neighbours = useMemo(() => new Set(details ? [...details.outgoing, ...details.incoming].map(item => item.other?.id) : []), [details]);
  const matches = useMemo(() => searchNodes(graph, query), [graph, query]);
  // As in the mock: the most mentioned entities drawn in the current view.
  const top = useMemo(() => layout ? topEntities({ nodes: layout.nodes.map(node => node.raw) }) : [], [layout]);

  useEffect(() => { if (selected && restoredHistory.current !== history) heading.current?.focus(); }, [selected]);
  // Wheel zoom needs a non-passive listener to keep the page from scrolling.
  useEffect(() => {
    const node = canvasNode;
    if (!node) return undefined;
    const wheel = event => {
      event.preventDefault();
      const rect = node.getBoundingClientRect();
      zoomAt(event.deltaY < 0 ? 1.15 : 1 / 1.15, event.clientX - rect.left, event.clientY - rect.top);
    };
    node.addEventListener('wheel', wheel, { passive: false });
    return () => node.removeEventListener('wheel', wheel);
  }, [canvasNode, box.W, box.H]);

  // The reference's view: the frame fitted to the canvas, zoom k growing
  // distances by k and node and label sizes by its square root.
  const fit = layout ? Math.min(box.W / layout.W, box.H / layout.H) : 1;
  const radius = fit * Math.sqrt(view.k);
  const labelSize = Math.max(fullscreen ? 16 : MIN_LABEL, LABEL * radius);
  const screen = node => ({ x: box.W / 2 + (node.x - layout.W / 2) * fit * view.k + view.x,
    y: box.H / 2 + (node.y - layout.H / 2) * fit * view.k + view.y });
  function fitVisible() {
    if (!layout || !neighborhood || !selected) { setView(FIT); return; }
    const visible = layout.nodes.filter(node => node.id === selected || neighbours.has(node.id));
    if (!visible.length) { setView(FIT); return; }
    const xs = visible.map(node => node.x), ys = visible.map(node => node.y);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    const k = clampZoom(Math.min(Math.max(1, box.W - 88) / Math.max(1, (x1 - x0) * fit),
      Math.max(1, box.H - 88) / Math.max(1, (y1 - y0) * fit)));
    setView({ k, x: -(0.5 * (x0 + x1) - layout.W / 2) * fit * k,
      y: -(0.5 * (y0 + y1) - layout.H / 2) * fit * k });
  }
  // Zoom keeping the point under (px, py) fixed; centre by default.
  function zoomAt(factor, px = box.W / 2, py = box.H / 2) {
    setView(current => {
      const k = clampZoom(current.k * factor), ratio = k / current.k;
      return { k, x: (px - box.W / 2) * (1 - ratio) + current.x * ratio, y: (py - box.H / 2) * (1 - ratio) + current.y * ratio };
    });
  }
  const pan = (dx, dy) => setView(current => ({ ...current, x: current.x + dx, y: current.y + dy }));
  const select = id => {
    // Search covers the whole received snapshot, including nodes outside the
    // ranked overview. Reveal the selected node without another server read.
    if (!layout?.nodes.some(node => node.id === id)) { setMode('all'); setView(FIT); }
    setHistory(items => items[items.length - 1] === id ? items : [...items, id]);
    setQuery('');
  };
  useEffect(() => {
    if (!answerGraph && initialNode?.graph === graph && graph.nodes.some(node => node.id === initialNode.id)) select(initialNode.id);
  }, [initialNode, corpus]);
  const keys = event => {
    const step = 48, actions = { ArrowLeft: () => pan(step, 0), ArrowRight: () => pan(-step, 0), ArrowUp: () => pan(0, step),
      ArrowDown: () => pan(0, -step), '+': () => zoomAt(1.25), '=': () => zoomAt(1.25), '-': () => zoomAt(0.8), '0': fitVisible };
    if (!actions[event.key]) return;
    event.preventDefault();
    actions[event.key]();
  };

  const nodes = layout ? layout.nodes.filter(node => !neighborhood || !selected || node.id === selected || neighbours.has(node.id))
    .map(node => ({ ...node, ...screen(node), r: node.r * radius })) : [];
  const byId = new Map(nodes.map(node => [node.id, node]));
  const dim = id => selected && id !== selected && !neighbours.has(id);
  const labelled = nodes.filter(node => node.id === selected || neighbours.has(node.id) || (!selected && (answerGraph || node.hub || view.k > 1.6)))
    .sort((a, b) => (b.id === selected) - (a.id === selected) || (b.raw.mentions || 0) - (a.raw.mentions || 0));
  const selectedNode = selected ? byId.get(selected) : null;
  const captionSize = fullscreen ? 18 : LABEL;
  const caption = selectedCaption(selectedNode, nodes, box, captionSize);
  const secondaryLabels = placeExplorerLabels(labelled.filter(item => item.id !== selected), nodes, labelSize, box, caption);
  const node = details?.node;
  const shownEdges = layout ? layout.edges.filter(edge => byId.has(edge.from) && byId.has(edge.to)) : [];
  const drawnCount = layout ? `${count(nodes.length, 'node', 'nodes')} and ${count(shownEdges.length, 'relation', 'relations')} shown` : 'Nothing to draw';
  const received = `${graph.nodes.length} / ${graph.totalNodes ?? 'unknown'} nodes · ${graph.edges.length} / ${graph.totalEdges ?? 'unknown'} relations received`;

  const content = <>
    <div ref={contentRef} className={'hm-space-graph-explorer' + (fullscreen ? ' is-fullscreen' : '')} data-graph-explorer="">
      <div className="hm-space-graph-explorer-main">
        <div className="hm-space-graph-bar">
          {!answerGraph && <ToggleGroup aria-label="Nodes shown" value={[mode]} onValueChange={value => { if (value.length) { setMode(value[0]); setView(FIT); } }}>
            <ToggleGroupItem value="connected">Most connected</ToggleGroupItem>
            <ToggleGroupItem value="all">All nodes</ToggleGroupItem>
          </ToggleGroup>}
          <Hit><Button variant="secondary" size="sm" onClick={fitVisible}>Fit graph</Button></Hit>
          {selected ? <Hit><Button variant="secondary" size="sm" onClick={() => {
            if (!neighborhood) setMode('all');
            setNeighborhood(value => !value);
          }}>
            {neighborhood ? 'Show full graph' : 'Show neighborhood'}</Button></Hit> : null}
          <span className="hm-space-graph-zoom">
            <Hit><Button variant="secondary" size="icon-sm" aria-label="Zoom out" onClick={() => zoomAt(0.8)}>−</Button></Hit>
            <Hit><Button variant="secondary" size="icon-sm" aria-label="Zoom in" onClick={() => zoomAt(1.25)}>+</Button></Hit>
          </span>
          {!embedded && <Hit><Button variant="secondary" size="sm" ref={fullscreenButton} onClick={() => setFullscreen(value => !value)}>
            {fullscreen ? 'Exit full screen' : 'Full screen'}</Button></Hit>}
          {!embedded && closeLabel !== 'Close' && <Hit><DialogClose size="sm">{closeLabel}</DialogClose></Hit>}
          <span className="hm-space-graph-legend">
            {layout?.types.slice(0, 6).map(type => <span key={type.type}>
              <i className="hm-space-graph-key" style={{ background: `radial-gradient(circle at 30% 34%, ${type.mesh.glow} 0%, transparent 70%), ${type.mesh.base}` }} />{type.type}</span>)}
            <span><i className="hm-space-graph-key is-document" />Document</span>
            <span><i className="hm-space-graph-key-line" />Mentions</span>
          </span>
        </div>
        {graph.truncated || (!answerGraph && partial) ? <p className="hm-space-graph-muted" data-graph-bounded="">
          {graph.truncated ? 'Bounded preview: some nodes or relations are outside this snapshot. Relations and sources describe only what is shown.'
            : 'Partial graph: nodes and relations may be missing. Relations and sources describe only what is shown.'}</p> : null}
        {!answerGraph && stale ? <p className="hm-space-graph-warn">Last known graph: the latest refresh failed.</p> : null}
        <div ref={canvas} className="hm-space-graph-canvas" tabIndex={0} role="group" aria-label="Graph canvas"
          aria-describedby={`${uid}Hint`} onKeyDown={keys}
          onPointerDown={event => {
            if (event.target.closest('[data-node]')) return;
            drag.current = { x: event.clientX, y: event.clientY, view };
            event.currentTarget.setPointerCapture(event.pointerId);
          }}
          onPointerMove={event => {
            const start = drag.current;
            if (start) setView({ ...start.view, x: start.view.x + event.clientX - start.x, y: start.view.y + event.clientY - start.y });
          }}
          onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }}>
          {layout ? <svg width={box.W} height={box.H} viewBox={`0 0 ${box.W} ${box.H}`} role="group" aria-label="Graph nodes">
            <MeshDefs uid={uid} meshes={nodes.filter(item => item.mesh).map(item => item.mesh)} />
            {shownEdges.map((edge, index) => {
              const active = selected ? edge.from === selected || edge.to === selected : !!answerGraph;
              return <path key={index} d={edgePath(byId.get(edge.from), byId.get(edge.to))}
                className={`hm-space-graph-edge${edge.type === 'MENTIONS' ? ' is-mention' : ''}${active ? ' is-active' : selected ? ' is-dim' : ''}`} />;
            })}
            {nodes.map(item => <g key={item.id} data-node={item.id} role="button" tabIndex={0}
              aria-label={`Inspect ${item.label}`} aria-pressed={item.id === selected} onClick={() => select(item.id)}
              onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); select(item.id); } }}
              className={`hm-space-graph-node${item.id === selected ? ' is-selected' : ''}${dim(item.id) ? ' is-dim' : ''}`}>
              <circle cx={item.x} cy={item.y} r={Math.max(item.r + 4, 22)} className="hm-space-graph-target" />
              {item.doc ? <rect x={item.x - item.r} y={item.y - item.r} width={item.r * 2} height={item.r * 2} rx="2" className="hm-space-graph-doc" />
                : <><circle cx={item.x} cy={item.y} r={item.r} className="hm-space-graph-mesh" style={{ fill: item.mesh.base }} />
                  <circle cx={item.x} cy={item.y} r={item.r} fill={`url(#${uid}-${item.mesh.key})`} /></>}
              <title>{`${item.label} · ${item.type}`}</title>
            </g>)}
            {caption ? <g pointerEvents="none">
              <line data-graph-label-link={selected} x1={selectedNode.x} y1={selectedNode.y}
                x2={Math.max(caption.x, Math.min(caption.x + caption.w, selectedNode.x))}
                y2={Math.max(caption.y, Math.min(caption.y + caption.h, selectedNode.y))} className="hm-space-graph-caption-link" />
              <rect x={caption.x} y={caption.y} width={caption.w} height={caption.h} rx="4" className="hm-space-graph-selected-caption" />
              <text x={caption.x + 8} y={caption.y + captionSize + 4} className="hm-space-graph-label" data-label-for={selected}
                style={{ fontSize: captionSize }}>{caption.text}</text>
            </g> : null}
            {secondaryLabels.map(label => <text key={label.id} x={label.x} y={label.y} textAnchor={label.anchor}
              className="hm-space-graph-label" style={{ fontSize: `${labelSize}px` }} data-label-for={label.id}>{label.label}</text>)}
          </svg> : <p className="hm-space-graph-muted">No node to draw in this view.</p>}
        </div>
        <p id={`${uid}Hint`} className="hm-space-graph-muted">Drag to move, scroll or use + and − to zoom, then Fit graph. Select a node to read its relations and sources. On the focused graph, arrow keys move it and 0 fits it.</p>
      </div>
      <aside className="hm-space-graph-side" aria-label="Node details">
        <Input ref={searchInput} type="search" aria-label="Find a node" placeholder="Find by name or type" value={query} onChange={event => {
          setQuery(event.target.value); setHistory([]); setNeighborhood(false);
        }} />
        {matches ? matches.total ? <div className="hm-space-graph-stack">
          <p className="hm-space-graph-muted" role="status">{`${count(matches.total, 'match', 'matches')}${matches.total > matches.shown.length ? ` · first ${matches.shown.length} shown, refine your search` : ''}`}</p>
          <NodeList nodes={matches.shown} onSelect={select} />
        </div> : <EmptyState headingLevel={4} title="No matching node" description="Try another name or type."
          actions={<Button variant="secondary" size="sm" onClick={() => { setQuery(''); searchInput.current?.focus(); }}>Clear search</Button>} /> : null}
        {!matches && node ? <div className="hm-space-graph-stack" data-graph-details="">
          <div className="hm-space-graph-nav">
            <Hit><Button variant="ghost" size="sm" disabled={history.length < 2} onClick={() => setHistory(items => items.slice(0, -1))}>← Back</Button></Hit>
            <Hit><Button variant="ghost" size="sm" aria-label="Close node details" onClick={() => { setHistory([]); setNeighborhood(false); searchInput.current?.focus(); }}>Close</Button></Hit>
          </div>
          <div className="hm-space-graph-badges"><Badge color={isDocument(node) ? 'gray' : 'teal'}>{kindOf(node)}</Badge>
            {!isDocument(node) ? <Badge>{count(node.mentions || 0, 'mention', 'mentions')}</Badge> : null}</div>
          <h3 ref={heading} tabIndex={-1} className="hm-space-graph-heading">{node.label}</h3>
          {onAsk && !isDocument(node) ? <Button variant="secondary" size="sm" onClick={() => onAsk(node.label)}>Ask about this concept</Button> : null}
          {fullscreen ? <section className="hm-space-graph-stack hm-space-graph-facts">
            <h4>Facts</h4><p>{node.description || `No factual description returned for this ${isDocument(node) ? 'document' : 'entity'}.`}</p>
          </section> : node.description ? <p>{node.description}</p> : null}
          {isDocument(node) ? <p className="hm-space-graph-muted">Document reader identity is not returned in this projection.</p> : null}
          <section className="hm-space-graph-stack"><h4>{`Outgoing relations · ${details.outgoing.length}`}</h4>
            <Related direction={fullscreen && '→'} list={details.outgoing} empty="No relation in this direction." onSelect={select} /></section>
          <section className="hm-space-graph-stack"><h4>{`Incoming relations · ${details.incoming.length}`}</h4>
            <Related direction={fullscreen && '←'} list={details.incoming} empty="No relation in this direction." onSelect={select} /></section>
          {/* The sanitised projection has no source list: sources are the
              documents whose MENTIONS relation reaches this entity. */}
          {!isDocument(node) ? <section className="hm-space-graph-stack"><h4>{`Source documents · ${details.documents.length}`}</h4>
            {details.documents.length ? <NodeList nodes={details.documents} onSelect={select} />
              : <p className="hm-space-graph-muted">No source document received for this node.</p>}</section> : null}
        </div> : null}
        {!matches && !node ? <div className="hm-space-graph-stack">
          <h4>{answerGraph ? 'In this answer' : 'Most mentioned'}</h4>
          <NodeList nodes={answerGraph ? graph.nodes : top} onSelect={select} />
        </div> : null}
      </aside>
    </div>
    {embedded ? <p className="hm-space-graph-muted">{received} · {drawnCount}</p> : null}
  </>;
  return embedded ? content : <Dialog open={dialogOpen} onOpenChange={value => { closing.current = !value; setDialogOpen(value); }} size="lg"
    title={<span className="hm-space-graph-title">Knowledge graph <Badge color="teal">LONG</Badge></span>}
    description={answerGraph ? `${source} · Answer graph · ${drawnCount}` : `${source} · ${count(entities, 'entity', 'entities')} · ${count(relations, 'relation', 'relations')} · ${received} · ${drawnCount}`}
    footer={questionPanel ? questionPanel(showAnswer) : <DialogClose>Close</DialogClose>}>{content}</Dialog>;
}
