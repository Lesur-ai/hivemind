// Deterministic force layouts for the Space graph (#1512, reference 935a33f0).
// Both run to rest synchronously before painting; no simulation keeps ticking.
import { forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY } from 'd3-force';
import { forceCenter as forceCenter3, forceLink as forceLink3, forceManyBody as forceManyBody3,
  forceSimulation as forceSimulation3 } from 'd3-force-3d';
import { getAvatarMeshPaint } from '@lesur-ai/hivemind-ui';
import { isDocument, kindOf } from './model.js';

// Entity nodes take the DS flat mesh paint of their type, so a type keeps one
// look on every graph surface; documents stay neutral.
const meshes = new Map();
export function meshOf(type) {
  if (!meshes.has(type)) {
    const paint = getAvatarMeshPaint(type);
    meshes.set(type, { key: `m${meshes.size}`, base: paint.base, glow: paint.secondary });
  }
  return meshes.get(type);
}

function ranked(view, entities, documents) {
  return [...view.nodes.filter(node => !isDocument(node)).sort((a, b) => (b.mentions || 0) - (a.mentions || 0)).slice(0, entities),
    ...view.nodes.filter(isDocument).slice(0, documents)];
}
function linksOf(view, keep) {
  return view.edges.filter(edge => keep.has(edge.from) && keep.has(edge.to))
    .map(edge => ({ source: edge.from, target: edge.to, from: edge.from, to: edge.to, type: edge.type }));
}

/**
 * True 3D layout (d3-force-3d), centred and fitted per axis: the turning plane
 * (x, z) by its radius and the height by its own extent. Header preview only.
 */
export function layout3d(view, { entities = 40, documents = 8 } = {}) {
  const candidates = ranked(view, entities, documents);
  const links = linksOf(view, new Set(candidates.map(node => node.id)));
  const linked = new Set(links.flatMap(link => [link.from, link.to]));
  // A real nonempty snapshot may have no relations yet. Keep its nodes
  // inspectable instead of presenting it as an empty graph.
  const nodes = (linked.size ? candidates.filter(node => linked.has(node.id)) : candidates).map(node => ({ id: node.id, raw: node, label: node.label,
    doc: isDocument(node), mesh: isDocument(node) ? null : meshOf(kindOf(node)),
    size: isDocument(node) ? 3.2 : 4.5 + Math.min(6, Math.sqrt(node.mentions || 1)) }));
  if (!nodes.length) return null;
  const keep = new Set(nodes.map(node => node.id));
  const kept = links.filter(link => keep.has(link.from) && keep.has(link.to));
  forceSimulation3(nodes, 3).force('link', forceLink3(kept).id(d => d.id).distance(28).strength(0.5))
    .force('charge', forceManyBody3().strength(-45)).force('center', forceCenter3()).stop().tick(300);
  const mean = axis => nodes.reduce((sum, node) => sum + node[axis], 0) / nodes.length;
  const [mx, my, mz] = ['x', 'y', 'z'].map(mean);
  for (const node of nodes) { node.x -= mx; node.y -= my; node.z -= mz; }
  const radius = Math.max(...nodes.map(node => Math.hypot(node.x, node.z)), 1);
  const height = Math.max(...nodes.map(node => Math.abs(node.y)), 1);
  for (const node of nodes) { node.x /= radius; node.z /= radius; node.y /= height; }
  const byId = new Map(nodes.map(node => [node.id, node]));
  const hubs = new Set(nodes.filter(node => !node.doc).sort((a, b) => (b.raw.mentions || 0) - (a.raw.mentions || 0))
    .slice(0, 3).map(node => node.id));
  return { nodes, edges: kept.map(link => ({ a: byId.get(link.from), b: byId.get(link.to), type: link.type })), hubs };
}

/** Perspective projection of a 3D layout at one rotation angle (radians). */
export function project(node, { angle, W, H, float = 0, tilt = 0.32, distance = 2.8 }) {
  const x1 = node.x * Math.cos(angle) + node.z * Math.sin(angle), z1 = -node.x * Math.sin(angle) + node.z * Math.cos(angle);
  const y2 = node.y * Math.cos(tilt) - z1 * Math.sin(tilt), z2 = node.y * Math.sin(tilt) + z1 * Math.cos(tilt);
  const k = distance / (distance + z2);
  return { x: W / 2 + x1 * k * W * 0.4, y: H / 2 + y2 * k * H * 0.46 + float, k, z: z2 };
}

/**
 * 2D explorer layout, the reference's: link, charge, collision and gentle
 * centring in a W x H frame scaled from 420 x 190, run to rest, then each
 * axis fitted with a bounded stretch. `isolated` keeps unlinked nodes.
 */
export function layout2d(view, { entities = 120, documents = 40, W = 1400, H = 820, hubs: hubCount = 10, isolated = false } = {}) {
  const candidates = ranked(view, entities, documents);
  const links = linksOf(view, new Set(candidates.map(node => node.id)));
  const linked = new Set(links.flatMap(link => [link.from, link.to]));
  const raw = isolated || !linked.size ? candidates : candidates.filter(node => linked.has(node.id));
  if (!raw.length) return null;
  const keep = new Set(raw.map(node => node.id));
  const kept = links.filter(link => keep.has(link.from) && keep.has(link.to));
  const degree = new Map();
  for (const link of kept) for (const id of [link.from, link.to]) degree.set(id, (degree.get(id) || 0) + 1);
  const counts = new Map();
  for (const node of raw) if (!isDocument(node)) counts.set(kindOf(node), (counts.get(kindOf(node)) || 0) + 1);
  const types = [...counts.entries()].sort((a, b) => b[1] - a[1]).map(([type]) => ({ type, mesh: meshOf(type) }));
  const scale = Math.sqrt((W * H) / (420 * 190));
  const nodes = raw.map((node, index) => {
    const r = isDocument(node) ? 2.6 : 2.6 + Math.min(5, Math.sqrt(node.mentions || 1) * 0.9);
    return { id: node.id, raw: node, label: node.label, doc: isDocument(node), type: kindOf(node),
      mesh: isDocument(node) ? null : meshOf(kindOf(node)), r: r * Math.max(1, scale * 0.8),
      x: W / 2 + Math.cos(index) * 10, y: H / 2 + Math.sin(index) * 10 };
  });
  forceSimulation(nodes)
    .force('link', forceLink(kept).id(d => d.id).distance(link => (link.type === 'MENTIONS' ? 26 : 36) * scale).strength(0.6))
    .force('charge', forceManyBody().strength(-70 * scale).distanceMax(220 * scale))
    .force('collide', forceCollide(d => d.r + 3 * scale))
    .force('x', forceX(W / 2).strength(0.03 * (H / W) * 2))
    .force('y', forceY(H / 2).strength(0.14))
    .stop().tick(320);
  // Fit the rested layout into the frame with a margin for labels; each axis
  // fills the frame within a bounded stretch.
  const xs = nodes.map(node => node.x), ys = nodes.map(node => node.y);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const mx = 28 * Math.max(1, scale * 0.7), my = 16 * Math.max(1, scale * 0.7);
  const kx = (W - 2 * mx) / Math.max(x1 - x0, 1), ky = (H - 2 * my) / Math.max(y1 - y0, 1);
  const k = Math.min(kx, ky), sx = Math.min(kx, k * 1.8), sy = Math.min(ky, k * 1.8);
  const ox = (W - (x1 - x0) * sx) / 2, oy = (H - (y1 - y0) * sy) / 2;
  for (const node of nodes) { node.x = ox + (node.x - x0) * sx; node.y = oy + (node.y - y0) * sy; }
  const hubs = new Set(nodes.filter(node => !node.doc)
    .sort((a, b) => (degree.get(b.id) || 0) + (b.raw.mentions || 0) / 4 - (degree.get(a.id) || 0) - (a.raw.mentions || 0) / 4)
    .slice(0, hubCount).map(node => node.id));
  for (const node of nodes) node.hub = hubs.has(node.id);
  const byId = new Map(nodes.map(node => [node.id, node]));
  return { W, H, types, nodes,
    edges: kept.map(link => ({ a: byId.get(link.from), b: byId.get(link.to), from: link.from, to: link.to, type: link.type })) };
}
