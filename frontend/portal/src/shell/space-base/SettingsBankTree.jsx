import React, { useEffect, useRef } from 'react';
import { Badge, Banner, Button, Card, EmptyState, TreeView } from '@lesur-ai/hivemind-ui';
import { buildBankTree, bankFiles } from './bank-guide.js';

export function SettingsBankTree({ section, focusTree = false, onFocused, onRetry }) {
  const heading = useRef(null);
  const files = bankFiles(section?.data?.files);
  const items = buildBankTree(files);
  const settled = ['ready', 'empty', 'partial', 'stale', 'error', 'unauthorized'].includes(section?.status);

  useEffect(() => {
    if (!focusTree || !settled || !heading.current) return;
    heading.current.focus({ preventScroll: true });
    heading.current.scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    onFocused?.();
  }, [focusTree, onFocused, section?.status, section?.updatedAt, settled]);

  return <div className="hm-space-mid-tree-layout"><Card headingLevel={2} title={<span id="hmSpaceMidBankTree" ref={heading} tabIndex={-1}>Memory Bank structure <Badge color="purple">MID</Badge></span>}
    description="How the consolidation rules organize the Memory Bank. Each file builds on its parent.">
    {['error', 'unauthorized'].includes(section?.status) && !section.data
      ? <Banner status={section.status === 'unauthorized' ? 'warning' : 'danger'} title="Couldn’t load the file tree">
        <p>Refresh the Space or check access to view the current file list.</p>
        <span className="hm-space-base-hit"><Button variant="secondary" size="sm" onClick={onRetry}>Retry</Button></span>
      </Banner>
      : (section?.status === 'loading' && !section.data) || !section
        ? <p role="status">Loading Memory Bank files…</p>
        : <>
          {section.status === 'loading' ? <p role="status">Refreshing Memory Bank files…</p> : null}
          {section.status === 'stale' ? <Banner status="warning" title="Showing the last available file list">
            <span className="hm-space-base-hit"><Button variant="secondary" size="sm" onClick={onRetry}>Retry</Button></span>
          </Banner> : null}
          {items.length ? <TreeView aria-label="Memory Bank structure" items={items} defaultExpandedIds={files.map(file => file.filename)} />
            : <EmptyState headingLevel={3} title="No bank files" description="The tree will show files when the bank contains a committed snapshot." />}
        </>}
  </Card></div>;
}
