import { useLayoutEffect, useState } from 'react';
import './shelf.css';

/**
 * A list-and-reader shelf fills the window below the page header (Product Designer, 2026-11-17): it measures how far
 * down the page it starts, and how much of the window the Portal's sticky top bar keeps covered, so the list stays in
 * view below that bar. Shared by the LONG archives and the MID bank files; the `hm-archive-shelf` classes are in shelf.css.
 */
export function useShelfFill() {
  // A callback ref: the shelf may appear after its data loads, and the measure must start then.
  const [node, shelf] = useState(null);
  useLayoutEffect(() => {
    if (!node || typeof ResizeObserver !== 'function') return undefined;
    const measure = () => {
      const top = `${Math.max(0, Math.round(node.getBoundingClientRect().top + window.scrollY))}px`;
      if (node.style.getPropertyValue('--hm-archive-shelf-top') !== top) node.style.setProperty('--hm-archive-shelf-top', top);
      const bar = node.closest('main')?.parentElement?.querySelector(':scope > header');
      const covered = `${bar && getComputedStyle(bar).position === 'sticky' ? Math.round(bar.getBoundingClientRect().height) : 0}px`;
      if (node.style.getPropertyValue('--hm-archive-shelf-covered') !== covered) node.style.setProperty('--hm-archive-shelf-covered', covered);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(document.body);
    window.addEventListener('resize', measure);
    return () => { observer.disconnect(); window.removeEventListener('resize', measure); };
  }, [node]);
  return shelf;
}
