// Pure state and snapshot helpers for the Space graph (#1512). No reads, no
// DOM, no layout engine: the bounded, sanitised graph_status projection is
// the only input, and nothing here can reach an entity outside it.
import { knownCount } from '../contracts.js';
import { documentaryExists, documentaryGraph } from '../documentary.js';

export const GRAPH_READER = 'graph';
// The header shows both LONG graphs at once (Product Designer decision, 2026-11-17): the Memory Vault and the
// Documents graph are separate memories (#1693), each read by its own fixed frame reader. GRAPH_READER keeps
// its route policy for the Memory tier, the ontology and the routed explorer.
export { DOCUMENTS_READER, VAULT_READER } from '../contracts.js';
/** The memory shown in front of the header by default: Documents on its own tab, the Memory Vault elsewhere. */
export const frontMemory = route => route?.tab === 'documents' ? 'documents' : 'vault';
export const SEARCH_LIMIT = 20;

/**
 * The node a LONG reader asks the header graph to open on (#2702), found in the graph's own view: by document_id for a
 * document, else by label and type (the label alone when no node has that type). An identifier from another read is
 * never trusted, and nothing is returned when the view does not hold the target.
 */
export function findTarget(view, target) {
  const nodes = Array.isArray(view?.nodes) ? view.nodes : [];
  if (target?.documentId) return nodes.find(node => node.node_type === 'document' && node.document_id === target.documentId);
  return nodes.find(node => node.node_type !== 'document' && node.label === target.label && (!target.type || node.type === target.type))
    || nodes.find(node => node.node_type !== 'document' && node.label === target.label);
}

const text = value => typeof value === 'string' ? value : value == null ? '' : String(value);
const usable = status => ['ready', 'partial', 'stale', 'loading'].includes(status);

// Explorer selections use IDs local to one graph response. A metadata refresh
// must keep that view's identity, while a fresh graph response gets a new view.
const viewsByProjection = new WeakMap();

export function graphView(data) {
  const projection = data?.graph_view;
  if (!projection || projection.status !== 'ok' || !Array.isArray(projection.nodes)) return null;
  const cached = viewsByProjection.get(projection);
  if (cached) return cached;
  const nodes = projection.nodes.filter(node => node && typeof node.id === 'string' && node.id)
    .map(node => node.node_type === 'document' && typeof node.filename === 'string' && node.filename
      ? { ...node, label: node.filename } : node);
  const ids = new Set(nodes.map(node => node.id));
  const edges = (Array.isArray(projection.edges) ? projection.edges : [])
    .filter(edge => edge && typeof edge.from === 'string' && typeof edge.to === 'string'
      && (ids.has(edge.from) || ids.has(edge.to)));
  const totalNodes = knownCount(projection.total_node_count), totalEdges = knownCount(projection.total_edge_count);
  const result = Object.freeze({ nodes, edges, truncated: projection.truncated === true,
    totalNodes: totalNodes !== null && totalNodes >= nodes.length ? totalNodes : null,
    totalEdges: totalEdges !== null && totalEdges >= edges.length ? totalEdges : null });
  viewsByProjection.set(projection, result);
  return result;
}

/**
 * Honest presentation state of the graph section. Display-only: it never
 * decides memory, audit, recovery or permission questions.
 */
export function graphState(section, metadata) {
  const status = section?.status || 'idle';
  if (metadata?.status === 'unauthorized' || status === 'unauthorized') return { kind: 'unauthorized' };
  // Same rule as the frame's tab slots: graph data shows only while current
  // space metadata is available, so a refusal stays latched through loading
  // and failed rechecks until access is revalidated.
  if (!metadata?.data) return { kind: metadata?.status === 'error' ? 'error' : 'loading' };
  const data = usable(status) ? section.data : null;
  if (!data) return { kind: status === 'error' ? 'error' : 'loading' };
  // A retry after a failed read stays the last known graph until a read answers (#2178, #2697).
  const stale = status === 'stale' || section.unconfirmed === true;
  const partial = status === 'partial' || data.status === 'partial';
  // graph_status: embedded runtime not yet bound, or no LONG connection at all.
  if (data.bound === false) return { kind: 'unbound', stale };
  if (data.connected === false) return { kind: 'unconfigured', stale };
  if (data.reachable === false) return { kind: 'unreachable', stale };
  const graph = graphView(data);
  if (!graph) return { kind: 'unavailable', stale };
  const stats = data.graph_stats || {};
  return { kind: 'ready', stale, partial, view: graph, documents: knownCount(stats.document_count),
    entities: knownCount(stats.entity_count), relations: knownCount(stats.relation_count) };
}

/** Documents of the graph that was read, or null: a Memory Vault count is never a document count. */
export function documentCount(snapshot) {
  const section = snapshot.sections[GRAPH_READER];
  return ['ready', 'partial'].includes(section?.status) && section.data?.archive !== true
    ? knownCount(section.data?.graph_stats?.document_count) : null;
}

/**
 * Which memory the header graph shows (#1693). There is no selector: the route fixes it on the
 * two tabs that own a graph, and the other tabs show the long-memory graph (Memory Vault) unless
 * documents were indexed. `null` leaves the choice to `graphAuto`, which reads the documentary
 * status the Overview already performs, so deciding costs no request.
 */
export function graphSource({ route }) {
  if (route.tab === 'documents') return 'documents';
  if (route.tab === 'memory' && route.tier === 'long') return 'archive';
  return null;
}

/**
 * true = Memory Vault, false = documentary graph, null = nothing to decide with.
 * A composition without the Overview keeps reading the documentary graph, as before.
 */
export function graphAuto({ sections, early }) {
  if (!Object.hasOwn(sections, 'overviewAlerts')) return false;
  // The documentary status of this very refresh, published by the Overview read as soon as it answered.
  if (early?.has('documentary')) {
    const answer = early.get('documentary');
    return !documentaryExists(answer && answer.archive !== true ? answer : null);
  }
  const alerts = sections.overviewAlerts;
  if (!['ready', 'partial'].includes(alerts.status) || !alerts.data) return null;
  return !documentaryExists(documentaryGraph({ sections, graphArchive: false }));
}

export const isDocument = node => node?.node_type === 'document';
export const kindOf = node => isDocument(node) ? 'Document' : text(node?.type) || 'Entity';
export const relationLabel = type => text(type).toLowerCase().replace(/_/g, ' ') || 'related to';

/** Local search over the received snapshot only. */
export function searchNodes(graph, query, limit = SEARCH_LIMIT) {
  const needle = text(query).trim().toLowerCase();
  if (!needle) return null;
  const all = graph.nodes.filter(node => `${text(node.label)} ${kindOf(node)}`.toLowerCase().includes(needle));
  return { total: all.length, shown: all.slice(0, limit) };
}

/** Relations of one received node; neighbours are always snapshot nodes. */
export function nodeDetails(graph, id) {
  const byId = new Map(graph.nodes.map(node => [node.id, node]));
  const node = byId.get(id);
  if (!node) return null;
  const outgoing = graph.edges.filter(edge => edge.from === id).map(edge => ({ type: edge.type, other: byId.get(edge.to) }));
  const incoming = graph.edges.filter(edge => edge.to === id).map(edge => ({ type: edge.type, other: byId.get(edge.from) }));
  const documents = isDocument(node) ? [] : [...new Map(incoming.concat(outgoing)
    .filter(item => isDocument(item.other)).map(item => [item.other.id, item.other])).values()];
  return { node, outgoing, incoming, documents };
}

export function topEntities(graph, count = 10) {
  return graph.nodes.filter(node => !isDocument(node))
    .sort((a, b) => (b.mentions || 0) - (a.mentions || 0)).slice(0, count);
}

// Labels go right of their node, else left, wholly inside the W x H drawing (#3103): a name that fits on neither
// side is shortened with "…", else left out. One that would overlap a label already placed is dropped (the node
// keeps its title and list entries).
export function placeLabels(nodes, size, { W, H }, measure = value => value.length * size * 0.56, max = 22) {
  const placed = [], out = [], height = size * 1.2;
  for (const node of nodes) {
    // Glyphs and their halo reach slightly further than the box compared between labels.
    if (node.y < size * 0.75 || node.y > H - size * 0.75) continue;
    const original = text(node.label);
    for (let length = Math.min(max, original.length); length >= Math.min(2, original.length); length -= 1) {
      const label = original.length > length ? `${original.slice(0, length - 1)}…` : original, width = measure(label);
      const options = [{ x: node.x + node.r + 4, anchor: 'start', x0: node.x + node.r + 4 },
        { x: node.x - node.r - 4, anchor: 'end', x0: node.x - node.r - 4 - width }]
        .filter(o => o.x0 >= 2 && o.x0 + width <= W - 2);
      if (!options.length) continue;
      const fit = options.find(o => !placed.some(p => o.x0 < p.x1 && o.x0 + width > p.x0
        && node.y - height / 2 < p.y1 && node.y + height / 2 > p.y0));
      if (fit) {
        placed.push({ x0: fit.x0, x1: fit.x0 + width, y0: node.y - height / 2, y1: node.y + height / 2 });
        out.push({ id: node.id, label, x: fit.x, y: node.y + size * 0.35, anchor: fit.anchor });
      }
      break;
    }
  }
  return out;
}

/** Place best-effort explorer labels inside the canvas, without covering shapes. */
export function placeExplorerLabels(nodes, shapes, size, { W, H }, reserved = null) {
  const boxes = reserved ? [reserved] : [], result = [];
  const overlaps = (a, b) => a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
  const obstacles = shapes.map(node => ({ x: node.x - node.r - 2, y: node.y - node.r - 2, w: 2 * node.r + 4, h: 2 * node.r + 4 }));
  for (const node of nodes) {
    if (node.x < 0 || node.y < 0 || node.x > W || node.y > H) continue;
    const maxChars = Math.max(1, Math.min(30, Math.floor((W - 16) / (size * 1.4))));
    const original = text(node.label), h = size * 1.8;
    let label = '', box = null;
    for (let length = Math.min(maxChars, original.length); length >= 2 && !box; length -= 1) {
      label = original.length > length ? `${original.slice(0, length - 1)}…` : original;
      const w = Math.max(size, label.length * size * 1.4);
      const candidates = [
        { x: node.x + node.r + 6, y: node.y - h / 2, w, h, anchor: 'start' },
        { x: node.x - node.r - 6 - w, y: node.y - h / 2, w, h, anchor: 'end' },
        { x: node.x - w / 2, y: node.y - node.r - 6 - h, w, h, anchor: 'middle' },
        { x: node.x - w / 2, y: node.y + node.r + 6, w, h, anchor: 'middle' },
      ];
      box = candidates.find(item => item.x >= 3 && item.y >= 3 && item.x + item.w <= W - 3 && item.y + item.h <= H - 3
        && !boxes.some(other => overlaps(item, other)) && !obstacles.some(other => overlaps(item, other))) || null;
    }
    if (!box) continue;
    boxes.push(box);
    result.push({ id: node.id, label, anchor: box.anchor, x: box.anchor === 'start' ? box.x : box.anchor === 'end' ? box.x + box.w : box.x + box.w / 2,
      y: box.y + size * 1.3, bounds: box });
  }
  return result;
}

/** Place a compact selected marker within the canvas, clear of visible shapes. */
export function selectedCaption(node, nodes, { W, H }, fontSize = 13) {
  if (!node || node.x < 0 || node.x > W || node.y < 0 || node.y > H) return null;
  const h = fontSize + 11, margin = 3;
  const name = typeof node.label === 'string' ? node.label : '';
  const fullWidth = Math.max(84, Math.ceil(name.length * fontSize * 1.4 + 16));
  function find(w, text) {
  if (W < w + 2 * margin || H < h + 2 * margin) return null;
  const free = (x, y) => x >= margin && y >= margin && x + w <= W - margin && y + h <= H - margin
    && nodes.every(p => x + w <= p.x - p.r - 2 || x >= p.x + p.r + 2
      || y + h <= p.y - p.r - 2 || y >= p.y + p.r + 2);
  const near = [[node.x + node.r + 8, node.y - h / 2], [node.x - node.r - w - 8, node.y - h / 2],
    [node.x - w / 2, node.y - node.r - h - 8], [node.x - w / 2, node.y + node.r + 8]];
  let best = null, distance = Infinity;
  const consider = (x, y) => {
    if (!free(x, y)) return;
    const d = Math.hypot(x + w / 2 - node.x, y + h / 2 - node.y);
    if (d < distance) { best = { x, y, w, h, text }; distance = d; }
  };
  near.forEach(([x, y]) => consider(x, y));
  if (!best) for (let y = margin; y + h <= H - margin; y += 6) {
    for (let x = margin; x + w <= W - margin; x += 6) consider(x, y);
  }
  return best;
  }
  return name ? find(fullWidth, name) || find(84, 'Selected') : find(84, 'Selected');
}

// A slightly curved edge reads better than a straight segment in a dense graph.
export function edgePath(a, b) {
  const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2, dx = b.x - a.x, dy = b.y - a.y;
  return `M${a.x},${a.y} Q${mx - dy * 0.08},${my + dx * 0.08} ${b.x},${b.y}`;
}
