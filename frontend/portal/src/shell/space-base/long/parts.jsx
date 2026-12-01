import React from 'react';
import { Badge, Lozenge, Spinner } from '@lesur-ai/hivemind-ui';
import { TIER_OF_ORIGIN, formatAgo, formatDate } from './documents-model.js';

export function Loading({ children }) {
  return <div className="hm-ldocs-loading" role="status"><Spinner label="Loading" />{children}</div>;
}

export function StatusLozenge({ status }) {
  return <span className="hm-ldocs-status"><Lozenge status={status.tone}>{status.label}</Lozenge></span>;
}

// The tier badge and label come only from the origin field the server returned.
export function OriginBadge({ origin }) {
  return <span className="hm-ldocs-origin" data-origin={origin.known ? origin.value : ''}>
    <span className="hm-ldocs-sr">Origin: </span>
    {origin.known ? <Badge color={origin.value === 'mid_archive' ? 'purple' : 'teal'}>{TIER_OF_ORIGIN[origin.value]}</Badge> : null}
    <span className="hm-ldocs-muted">{origin.label}</span>
    {origin.raw ? <span className="hm-ldocs-mono">{origin.raw}</span> : null}
  </span>;
}

// Relative age, with the Portal's exact local time as the title when available.
export function Ago({ value }) {
  const stamp = value && typeof window.fmtTimestamp === 'function' ? window.fmtTimestamp(String(value)) : null;
  return <span title={stamp?.title || (value ? formatDate(value) : undefined)}>{formatAgo(value)}</span>;
}

export function Time({ value }) {
  const stamp = value && typeof window.fmtTimestamp === 'function' ? window.fmtTimestamp(String(value)) : null;
  if (stamp?.text) return <span title={stamp.title}>{[stamp.text, stamp.zone].filter(Boolean).join(' ')}</span>;
  return <span title={value || undefined}>{formatDate(value)}</span>;
}

// Date first, then the time in the secondary text colour (Product Designer, 2026-11-17); the full stamp stays in the title.
export function DateTime({ value }) {
  const date = value ? new Date(value) : null;
  if (!date || !Number.isFinite(date.getTime())) return <Time value={value} />;
  const stamp = typeof window.fmtTimestamp === 'function' ? window.fmtTimestamp(String(value)) : null;
  return <span className="hm-archive-captured" title={stamp?.title || String(value)}>
    <span>{date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })}</span>
    <span className="hm-archive-time">{date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })}</span>
  </span>;
}
