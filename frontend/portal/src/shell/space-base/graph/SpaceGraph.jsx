import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Badge, Button, Dialog, DialogClose, Spinner } from '@lesur-ai/hivemind-ui';
import { DOCUMENTS_READER, GRAPH_READER, VAULT_READER, findTarget, frontMemory, graphState, placeLabels, edgePath } from './model.js';
import { layout3d, project } from './layout.js';
import { GraphQuestion } from './SpaceAsk.jsx';
import { GraphExplorer } from './GraphExplorer.jsx';
import { count, MeshDefs, useBoxSize } from './shared.jsx';
import { longBinding } from '../documentary.js';
import './space-graph.css';

// Another part of the page (a LONG reader) asks the header graph to open on one entity or one document
// (Product Designer, 2026-11-17). The explorer matches the target in its own view: by document_id for a
// document, else by label and type, so ids from a separate read are never trusted.
const explores = new EventTarget();
export function exploreGraph(spaceId, target) {
  explores.dispatchEvent(new CustomEvent('explore', { detail: { spaceId, ...target } }));
}

const LONG = <Badge color="teal">LONG</Badge>;
const DOCS = <Badge color="orange">DOCS</Badge>;
const COPY = {
  loading: 'Loading the knowledge graph…',
  unauthorized: 'The knowledge graph is not available with your access.',
  error: 'Could not load the knowledge graph.',
  unbound: 'The knowledge graph appears after the first LONG indexing.',
  unconfigured: 'LONG memory is not connected for this space.',
  unreachable: 'The knowledge graph is unavailable while LONG memory is unreachable.',
  unavailable: 'The knowledge graph projection is unavailable.',
  partial: 'Graph data is incomplete. No nodes were received; the graph may contain more.',
  empty: 'Not enough linked entities to draw the knowledge graph yet.',
};

// Matches the system setting and follows its changes while mounted.
const motionQuery = () => typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
function useReducedMotion() {
  const [reduced, setReduced] = useState(() => !!motionQuery()?.matches);
  useEffect(() => {
    const query = motionQuery();
    if (!query) return undefined;
    const update = () => setReduced(query.matches);
    update();
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);
  return reduced;
}

function useDocumentVisible() {
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden');
  useEffect(() => {
    const update = () => setVisible(document.visibilityState !== 'hidden');
    document.addEventListener('visibilitychange', update);
    return () => document.removeEventListener('visibilitychange', update);
  }, []);
  return visible;
}

// Slow rotation clock, ~30 frames per second, resumed where it paused.
function useSpin(active) {
  const [time, setTime] = useState(0);
  const elapsed = useRef(0);
  useEffect(() => {
    if (!active) return undefined;
    let frame = 0, last = 0;
    const start = performance.now() - elapsed.current;
    const loop = now => {
      if (now - last > 33) { last = now; elapsed.current = now - start; setTime(elapsed.current); }
      frame = requestAnimationFrame(loop);
    };
    frame = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(frame);
  }, [active]);
  return time;
}

// Counts finished web font loads: names measured in a fallback font are then placed again, which a still graph
// would otherwise never do (#3103).
function useFontLoads() {
  const [loads, setLoads] = useState(0);
  useEffect(() => {
    const update = () => setLoads(count => count + 1);
    void document.fonts.ready.then(update);
    document.fonts.addEventListener('loadingdone', update);
    return () => document.fonts.removeEventListener('loadingdone', update);
  }, []);
  return loads;
}

// The painted width of a name in the header font, so the fit check is about what is drawn (#3103).
function textMeasure(stage) {
  if (!stage) return undefined;
  const pen = document.createElement('canvas').getContext('2d');
  pen.font = `12px ${getComputedStyle(stage).fontFamily}`;
  return value => pen.measureText(value).width;
}

function Graph3D({ layout, paused, uid = 'hmSpaceGraphHeader', labelled = true }) {
  const [box, { W, H }, stage] = useBoxSize({ W: 420, H: 180 });
  const fonts = useFontLoads();
  const measure = useMemo(() => textMeasure(stage), [stage, fonts]);
  const reduced = useReducedMotion();
  const visible = useDocumentVisible();
  const time = useSpin(!paused && !reduced && visible);
  const angle = time / 7000, float = Math.sin(time / 1600) * 3;
  const unit = Math.max(1.3, Math.min(W / 300, H / 120));
  const points = new Map(layout.nodes.map(node => [node.id, project(node, { angle, W, H, float })]));
  const depth = z => Math.max(0.25, Math.min(1, 0.65 - z * 0.45));
  const order = [...layout.nodes].sort((a, b) => points.get(b.id).z - points.get(a.id).z);
  const labels = !labelled ? [] : placeLabels(layout.nodes.filter(node => layout.hubs.has(node.id) && points.get(node.id).z < 0.3)
    .map(node => ({ ...node, ...points.get(node.id), r: node.size * points.get(node.id).k * unit })), 12, { W, H }, measure);
  return <div ref={box} className="hm-space-graph-stage" data-motion={reduced ? 'reduced' : paused || !visible ? 'paused' : 'running'}>
    <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} aria-hidden="true" focusable="false">
      <MeshDefs uid={uid} meshes={layout.nodes.filter(node => node.mesh).map(node => node.mesh)} />
      {layout.edges.map((edge, index) => {
        const a = points.get(edge.a.id), b = points.get(edge.b.id);
        return <path key={index} d={edgePath(a, b)} className={`hm-space-graph-edge${edge.type === 'MENTIONS' ? ' is-mention' : ''}`}
          style={{ opacity: depth((a.z + b.z) / 2) * 0.9 }} />;
      })}
      {order.map(node => {
        const point = points.get(node.id), r = node.size * point.k * unit;
        return node.doc
          ? <rect key={node.id} x={point.x - r} y={point.y - r} width={r * 2} height={r * 2} rx="1.5" className="hm-space-graph-doc" style={{ opacity: depth(point.z) }} />
          : <g key={node.id} style={{ opacity: depth(point.z) }}>
            <circle cx={point.x} cy={point.y} r={r} className="hm-space-graph-mesh" style={{ fill: node.mesh.base }} />
            <circle cx={point.x} cy={point.y} r={r} fill={`url(#${uid}-${node.mesh.key})`} />
          </g>;
      })}
      {labels.map(label => <text key={label.id} x={label.x} y={label.y} textAnchor={label.anchor} className="hm-space-graph-label">{label.label}</text>)}
    </svg>
  </div>;
}

// The question loader (Product Designer, 2026-11-17): the header graph in miniature, a dozen nodes turning in 3D.
const SPINNER_VIEW = {
  nodes: ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h', 'i'].map((id, index) => ({
    id, label: id, node_type: 'entity', type: ['Person', 'Team', 'System', 'Decision'][index % 4], mentions: 1 + (index * 7) % 9 })),
  edges: [['a', 'b'], ['b', 'c'], ['c', 'd'], ['d', 'e'], ['e', 'f'], ['f', 'g'], ['g', 'h'], ['h', 'i'], ['i', 'a'], ['a', 'e'], ['c', 'g']]
    .map(([from, to]) => ({ from, to, type: 'RELATED_TO' })),
};
// A connected neighbourhood of the header layout: the most connected node and its neighbours, breadth first,
// re-centred and re-scaled so the small graph fills its square.
function neighbourhood(full, limit = 14) {
  const links = new Map(full.nodes.map(node => [node.id, []]));
  for (const edge of full.edges) { links.get(edge.a.id).push(edge.b); links.get(edge.b.id).push(edge.a); }
  // No central hub (Product Designer, 2026-11-17): the most connected nodes are left out, so the small graph reads
  // as a mesh, not a star around one point.
  const byDegree = [...full.nodes].sort((a, b) => links.get(b.id).length - links.get(a.id).length);
  const hubs = new Set(byDegree.slice(0, Math.max(1, Math.round(byDegree.length / 12))).map(node => node.id));
  const start = byDegree.find(node => !hubs.has(node.id) && links.get(node.id).some(next => !hubs.has(next.id))) || byDegree[0];
  const picked = new Map([[start.id, start]]), queue = [start];
  while (queue.length && picked.size < limit) {
    for (const next of links.get(queue.shift().id)) {
      if (picked.size >= limit) break;
      if (!hubs.has(next.id) && !picked.has(next.id)) { picked.set(next.id, next); queue.push(next); }
    }
  }
  const mean = axis => [...picked.values()].reduce((sum, node) => sum + node[axis], 0) / picked.size;
  const [mx, my, mz] = ['x', 'y', 'z'].map(mean);
  const scale = Math.max(...[...picked.values()].map(node => Math.hypot(node.x - mx, node.y - my, node.z - mz)), 0.01);
  const nodes = [...picked.values()].map(node => ({ ...node, x: (node.x - mx) / scale, y: (node.y - my) / scale, z: (node.z - mz) / scale }));
  const byId = new Map(nodes.map(node => [node.id, node]));
  return { nodes, edges: full.edges.filter(edge => byId.has(edge.a.id) && byId.has(edge.b.id))
    .map(edge => ({ ...edge, a: byId.get(edge.a.id), b: byId.get(edge.b.id) })) };
}
export function GraphSpinner({ view, size = 64 }) {
  const layout = useMemo(() => {
    const full = view && layout3d(view);
    const near = full && full.edges.length >= 6 ? neighbourhood(full) : null;
    return near && near.nodes.length >= 6 && near.edges.length >= 5 ? near : neighbourhood(layout3d(SPINNER_VIEW), 9);
  }, [view]);
  const reduced = useReducedMotion();
  const time = useSpin(!reduced);
  const W = size, H = size, unit = size / 120;
  const angle = time / 650, tilt = 0.35 + Math.sin(time / 1400) * 0.3;
  const points = new Map(layout.nodes.map(node => [node.id, project(node, { angle, W: W * 0.9, H: H * 0.9, tilt, distance: 3 })]));
  const depth = z => Math.max(0.3, Math.min(1, 0.7 - z * 0.5));
  const order = [...layout.nodes].sort((a, b) => points.get(b.id).z - points.get(a.id).z);
  const uid = 'hmAskSpinner';
  return <svg className="hm-ask-graph" viewBox={`${-W * 0.05} ${-H * 0.05} ${W} ${H}`} width={W} height={H} aria-hidden="true" focusable="false">
    <MeshDefs uid={uid} meshes={layout.nodes.filter(node => node.mesh).map(node => node.mesh)} />
    {layout.edges.map((edge, index) => {
      const a = points.get(edge.a.id), b = points.get(edge.b.id);
      return <line key={index} x1={a.x} y1={a.y} x2={b.x} y2={b.y} className="hm-ask-graph-edge" style={{ opacity: depth((a.z + b.z) / 2) }} />;
    })}
    {order.map(node => {
      const point = points.get(node.id), r = Math.max(2.2, Math.min(5.5, node.size * point.k * unit));
      return node.doc
        ? <rect key={node.id} x={point.x - r} y={point.y - r} width={r * 2} height={r * 2} rx="1" className="hm-space-graph-doc" style={{ opacity: depth(point.z) }} />
        : <g key={node.id} style={{ opacity: depth(point.z) }}>
          <circle cx={point.x} cy={point.y} r={r} style={{ fill: node.mesh.base }} />
          <circle cx={point.x} cy={point.y} r={r} fill={`url(#${uid}-${node.mesh.key})`} />
        </g>;
    })}
  </svg>;
}

const VAULT_NAME = 'Memory Vault';
const DOCUMENTS_NAME = 'Documents';

// Honest wording per state. A Memory Vault that does not exist yet is not "LONG is not bound":
// the documentary status the Overview already read tells them apart.
function copyFor(kind, archive, binding, documents) {
  if (!archive) return kind === 'empty' && documents === 0 ? 'No document is indexed yet. The graph appears after the first LONG indexing.' : COPY[kind];
  if (['unbound', 'unconfigured'].includes(kind) || kind === 'empty') {
    if (binding === 'unbound') return 'The long-memory graph is generated automatically at the first MID memory compaction. You can already start ingesting documents.';
    if (binding === 'unconfigured') return 'LONG memory is not connected for this space.';
    return kind === 'empty' ? 'The Memory Vault has no linked entities yet.' : 'No Memory Vault yet. The first retained MID capture creates it.';
  }
  return ['unreachable', 'error', 'unavailable'].includes(kind) ? 'The Memory Vault is unavailable.' : COPY[kind];
}

function Message({ kind, stale, archive, binding, documents }) {
  return <div className="hm-space-graph is-message" role="status" data-graph-state={kind}>
    {kind === 'loading' ? <Spinner /> : archive ? LONG : DOCS}
    <p>{copyFor(kind, archive, binding, documents)}{stale ? ' Showing the last known state; refresh failed.' : ''}</p>
  </div>;
}

const SECTION_OF = { vault: VAULT_READER, documents: DOCUMENTS_READER };
const MEMORIES = ['vault', 'documents'];
const SCOPE_OF = { vault: 'memory-vault', documents: 'documents' };
// The swap animation runs this long; a hover cannot swap again before it ends.
const SWAP_MS = 800;

/**
 * Header slot: the two LONG graphs share one 3D space (Product Designer decision, 2026-11-17). The memory in
 * front is large and opens the explorer; the other one sits small and far back in the top-right corner. Hovering
 * or clicking it turns it to the front; the Documents tab brings Documents to the front, every other tab the
 * Memory Vault. A routed explorer keeps the route's memory alone. Reads nothing.
 */
export function SpaceGraph({ snapshot, returnToReader = false }) {
  const routed = snapshot.route.graph === true;
  const routedMemory = snapshot.graphArchive ? 'vault' : 'documents';
  const section = memory => routed && memory === routedMemory ? snapshot.sections[GRAPH_READER] : snapshot.sections[SECTION_OF[memory]];
  // The tab's memory comes first, unless its read settled with nothing to draw while the other one has nodes.
  const stateOf = memory => graphState(section(memory), snapshot.sections.metadata);
  const drawable = state => state.kind === 'ready' && state.view.nodes.length > 0;
  const tabMemory = frontMemory(snapshot.route), otherMemory = tabMemory === 'vault' ? 'documents' : 'vault';
  const tabState = stateOf(tabMemory);
  const fallback = tabState.kind !== 'loading' && !drawable(tabState) && drawable(stateOf(otherMemory));
  const preferred = routed ? routedMemory : fallback ? otherMemory : tabMemory;
  const [front, setFront] = useState(preferred);
  useEffect(() => { setFront(preferred); }, [preferred, snapshot.route.tab, snapshot.route.tier]);
  // After a swap the pointer must leave the background graph before hovering it swaps again, so the graph that
  // just moved back under a still pointer does not bounce straight to the front. A leave during the swap counts once
  // the swap has ended, so a pointer that left early and comes straight back over the background graph swaps.
  const hover = useRef({ left: true, until: 0 });
  const bring = memory => { hover.current = { left: false, until: performance.now() + SWAP_MS }; setFront(memory); };
  const rearm = () => { hover.current.left = true; };
  const onPointerMove = event => {
    if (event.pointerType === 'touch') return;
    const layer = event.target.closest?.('[data-graph-depth]');
    if (layer?.dataset.graphDepth !== 'back') rearm();
    else if (hover.current.left && performance.now() >= hover.current.until) bring(layer.dataset.graphMemory);
  };
  return <div className="hm-space-graph-source hm-space-graph-space" data-graph-scope={SCOPE_OF[front]}
    onPointerMove={routed ? undefined : onPointerMove} onPointerLeave={routed ? undefined : rearm}>
    {MEMORIES.map(memory => routed && memory !== front ? null
      : <div key={memory} className="hm-space-graph-layer" data-graph-depth={memory === front ? 'front' : 'back'} data-graph-memory={memory}>
        <GraphContent snapshot={snapshot} memory={memory} back={memory !== front} section={section(memory)}
          returnToReader={returnToReader} onFront={() => bring(memory)} />
      </div>)}
  </div>;
}

function GraphContent({ snapshot, returnToReader, memory, section, back = false, onFront }) {
  const archive = memory === 'vault';
  const state = useMemo(() => graphState(section, snapshot.sections.metadata), [section, snapshot.sections.metadata]);
  const layout = useMemo(() => state.view ? layout3d(state.view) : null, [state.view]);
  const [open, setOpen] = useState(false);
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  const [initial, setInitial] = useState(null);
  useEffect(() => { setOpen(false); setInitial(null); }, [snapshot.route.tab, snapshot.route.tier]);
  const latest = useRef({ state, layout, onFront, spaceId: snapshot.identity.spaceId });
  latest.current = { state, layout, onFront, spaceId: snapshot.identity.spaceId };
  useEffect(() => {
    const onExplore = event => {
      const { spaceId, memory: wanted, ...target } = event.detail || {};
      const current = latest.current;
      // A memory that has no graph to draw (not read, refused, or read empty) ignores the request: nothing opens, nothing moves.
      if (spaceId !== current.spaceId || wanted !== memory || current.state.kind !== 'ready' || !current.layout) return;
      const node = findTarget(current.state.view, target);
      setInitial(node ? { graph: current.state.view, id: node.id } : null);
      current.onFront?.();
      setOpen(true);
    };
    explores.addEventListener('explore', onExplore);
    return () => explores.removeEventListener('explore', onExplore);
  }, [memory]);
  const source = archive ? VAULT_NAME : DOCUMENTS_NAME;
  const binding = longBinding(snapshot);
  const routed = snapshot.route.graph === true;
  const close = () => {
    setOpen(false); setInitial(null);
    if (routed) void snapshot.select(snapshot.route.tab, snapshot.route.tier, snapshot.route.activity).catch(() => {});
  };
  // An explorer closed by a refused or emptied read never reopens by itself.
  if (open && (state.kind !== 'ready' || !layout)) setOpen(false);
  const kind = state.kind !== 'ready' ? state.kind : !layout ? (state.partial || state.view.truncated ? 'partial' : 'empty') : null;
  // The background graph only shows a graph it can draw; it has no caption and no explorer.
  if (back) return kind ? null : <button type="button" className="hm-space-graph" data-graph-back={SCOPE_OF[memory]}
    aria-label={`Show the ${source} graph in front`} onClick={onFront}><Graph3D layout={layout} uid={`hmSpaceGraph-${memory}`} labelled={false} /></button>;
  if (kind) {
    const message = <Message kind={kind} stale={state.stale} archive={archive} binding={binding} documents={state.documents} />;
    return <>{message}{routed ? <Dialog open title="Knowledge graph" description={source}
      onOpenChange={value => { if (!value) close(); }} footer={<>
        {kind === 'empty' ? <><Button variant="secondary" onClick={() => { void snapshot.select('documents').catch(() => {}); }}>Open Documents</Button>
          <Button variant="secondary" onClick={() => { void snapshot.select('overview').catch(() => {}); }}>Open Overview</Button></> : null}
        <DialogClose>{returnToReader ? 'Back to document' : 'Close'}</DialogClose></>}>{message}</Dialog> : null}</>;
  }
  const caption = state.stale ? 'Last known graph · refresh failed'
    : `${count(state.entities, 'entity', 'entities')} · ${count(state.relations, 'relation', 'relations')}`;
  return <>
    <button type="button" className="hm-space-graph" data-graph-state="ready" aria-label="Explore the knowledge graph"
      aria-haspopup="dialog" onClick={() => setOpen(true)}
      onPointerEnter={() => setHover(true)} onPointerLeave={() => setHover(false)}
      onFocus={() => setFocus(true)} onBlur={() => setFocus(false)}>
      <Graph3D layout={layout} paused={hover || focus || open} uid={`hmSpaceGraph-${memory}`} />
      <span className="hm-space-graph-caption">{archive ? LONG : DOCS}
        <span className={state.stale ? 'hm-space-graph-warn' : undefined}>{caption}</span>
        <span className="hm-space-graph-cta">Explore graph →</span>
      </span>
    </button>
    {open || routed ? <GraphExplorer graph={state.view} entities={state.entities} relations={state.relations}
      source={source} initialNode={initial}
      questionPanel={snapshot.actions.graphQuestion && (onGraph => <GraphQuestion onGraph={onGraph} key={snapshot.identity.spaceId + memory}
        snapshot={snapshot} scope={archive ? 'mid_archive' : 'document'} />)}
      partial={state.partial} stale={state.stale} onClose={close} closeLabel={returnToReader ? 'Back to document' : 'Close'} /> : null}
  </>;
}
