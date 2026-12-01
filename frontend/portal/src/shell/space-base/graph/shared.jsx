import React, { useEffect, useState } from 'react';

export const count = (value, one, many) => value === null ? `— ${many}` : `${value} ${value === 1 ? one : many}`;

/**
 * Pixel size of an element, so drawings fill it without stretching nodes.
 * A callback ref: the element may mount later than its owner (dialog portal).
 */
export function useBoxSize(fallback) {
  const [node, setNode] = useState(null);
  const [size, setSize] = useState(fallback);
  useEffect(() => {
    if (!node || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width > 40 && height > 40) setSize({ W: Math.round(width), H: Math.round(height) });
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [node]);
  return [setNode, size, node];
}

export function MeshDefs({ uid, meshes }) {
  return <defs>{[...new Map(meshes.map(mesh => [mesh.key, mesh])).values()].map(mesh =>
    <radialGradient key={mesh.key} id={`${uid}-${mesh.key}`} cx="30%" cy="34%" r="60%">
      <stop offset="0%" style={{ stopColor: mesh.glow, stopOpacity: 1 }} />
      <stop offset="40%" style={{ stopColor: mesh.glow, stopOpacity: 0.55 }} />
      <stop offset="87%" style={{ stopColor: mesh.glow, stopOpacity: 0 }} />
    </radialGradient>)}</defs>;
}
