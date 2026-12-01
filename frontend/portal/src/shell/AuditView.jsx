import React from 'react';
import {
  Badge, Banner, Button, Card, EmptyState, Input, Lozenge, Select, Spinner,
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@lesur-ai/hivemind-ui';
import './audit.css';

// Audit (#1482): the approved design-system composition (mock 1793312201-35bf)
// of the existing in-memory audit view. views-audit.js keeps the one request,
// the identity gate, the route/session guards, the payload and the literal
// filters; this view only draws the model it publishes. Every value is text.

const EVENT_OPTIONS = [
  { value: '', label: 'All event types' },
  ...['admin_tool_call', 'login_success', 'login_failed', 'auth_rejected'].map(value => ({ value, label: value })),
];
const EVENT_TONE = { login_success: 'success', login_failed: 'danger', auth_rejected: 'danger', admin_tool_call: 'neutral' };
const COLUMNS = ['Time', 'Event', 'Requested tool', 'Argument keys', 'Client', 'Auth type'];
const OVERFLOW = /^\+([1-9]\d*) more$/;

const absent = value => value === null || value === undefined || value === '';

function NotRecorded() {
  return <span className="hm-audit-muted" aria-label="Not recorded">—</span>;
}

function Code({ value }) {
  return absent(value) ? <NotRecorded /> : <code className="hm-audit-code">{String(value)}</code>;
}

function Time({ iso }) {
  const t = absent(iso) ? null : window.fmtTimestamp(iso);
  if (!t || !t.text) return <NotRecorded />;
  return <span className="hm-audit-time" title={t.title}>{t.text}{t.zone ? <>{' '}<span className="hm-audit-muted">{t.zone}</span></> : null}</span>;
}

function EventLozenge({ event }) {
  const value = absent(event) ? '' : String(event);
  return <span className="hm-audit-event"><Lozenge status={EVENT_TONE[value] || 'warning'}>{value || 'unknown'}</Lozenge></span>;
}

// Argument keys only, never values; the server's trailing `+N more` marker is
// told apart from a key.
function ArgumentKeys({ keys }) {
  if (keys === null || keys === undefined) return <NotRecorded />;
  if (!Array.isArray(keys) || keys.length === 0) return <span className="hm-audit-muted">No keys</span>;
  return <span className="hm-audit-keys">{keys.map((key, index) => {
    const text = String(key);
    return index === keys.length - 1 && OVERFLOW.test(text)
      ? <span key={index} className="hm-audit-overflow">{text}</span>
      : <Badge key={index}>{text}</Badge>;
  })}</span>;
}

function Events({ entries }) {
  return <div className="hm-audit-table">
    <Table aria-label="Audit events">
      <TableHeader><TableRow>{COLUMNS.map(label => <TableHead key={label} scope="col">{label}</TableHead>)}</TableRow></TableHeader>
      <TableBody>{entries.map((entry, index) => <TableRow key={index}>
        <TableCell><Time iso={entry.ts} /></TableCell>
        <TableCell><EventLozenge event={entry.event} /></TableCell>
        <TableCell><Code value={entry.tool} /></TableCell>
        <TableCell><ArgumentKeys keys={entry.arguments_keys} /></TableCell>
        <TableCell><Code value={entry.client} /></TableCell>
        <TableCell><Code value={entry.auth_type} /></TableCell>
      </TableRow>)}</TableBody>
    </Table>
  </div>;
}

// The Dashboard filter anatomy: a subtle label above each control. The
// controls stay editable in every state; the controller applies them. The two
// literal filters use the DS code font (Product Designer decision, 2026-11-07).
function Filters({ filters, onFilter }) {
  return <div className="hm-audit-filters" role="group" aria-label="Audit event filters">
    <div className="hm-audit-field">
      <span className="hm-audit-label" id="auditEventFilterLabel">Event type</span>
      <Select aria-labelledby="auditEventFilterLabel" name="audit-event" value={filters.event} options={EVENT_OPTIONS}
        onValueChange={value => onFilter('event', value ?? '')} />
    </div>
    <div className="hm-audit-field">
      <label className="hm-audit-label" htmlFor="auditToolFilter">Requested tool</label>
      <Input id="auditToolFilter" data-audit-literal="" value={filters.tool} placeholder="Literal tool text"
        autoComplete="off" spellCheck={false} onChange={event => onFilter('tool', event.target.value)} />
    </div>
    <div className="hm-audit-field">
      <label className="hm-audit-label" htmlFor="auditClientFilter">Client</label>
      <Input id="auditClientFilter" data-audit-literal="" value={filters.client} placeholder="Literal client text"
        autoComplete="off" spellCheck={false} onChange={event => onFilter('client', event.target.value)} />
    </div>
  </div>;
}

function Results({ view }) {
  if (view.phase === 'loading' || view.phase === 'idle') {
    return <div className="hm-audit-loading" role="status"><Spinner decorative /><span>Loading audit events…</span></div>;
  }
  if (view.phase !== 'loaded') {
    return view.notice?.kind === 'unavailable'
      ? <Banner status="warning" title="Audit unavailable">{view.notice.message}</Banner>
      : <Banner status="danger" title="Couldn't load audit events">{view.notice?.message}</Banner>;
  }
  return <>
    <div className="hm-audit-meta">
      <span><strong>{String(view.entries.length)}</strong>{` visible of ${view.fetched} fetched`}</span>
      <span className="hm-audit-muted">{`Server returned ${view.total}; ring capacity ${view.capacity}`}</span>
    </div>
    {view.fetched === 0
      ? <EmptyState headingLevel={3} title="No events recorded since last restart" description="A manual refresh reads this instance again." />
      : view.entries.length === 0
        ? <EmptyState headingLevel={3} title="No events match these filters" description="Change the event, requested tool, or client filter." />
        : <Events entries={view.entries} />}
    {/* Below the table, as the Dashboard table captions. */}
    {view.scopeNote ? <p className="hm-audit-note"><span className="hm-audit-label">Server scope note</span>{view.scopeNote}</p> : null}
  </>;
}

export function AuditView({ view }) {
  const admin = view.identity === 'admin';
  return <div className="hm-audit" data-audit-presentation="design-system">
    <header className="hm-audit-heading">
      <h1>Audit</h1>
      {admin ? <Button variant="secondary" disabled={view.phase === 'loading'} onClick={() => view.onRefresh()}>Refresh</Button> : null}
    </header>
    <Banner status="information" title="In-memory audit scope">
      <span className="hm-audit-scope">
        <span>This instance, since restart — console and auth events only, best-effort.</span>
        <span>MCP (<code className="hm-audit-code">/mcp</code>) tool calls are not individually audited here.</span>
        <span>Argument values, including space identifiers, are deliberately not stored; labels may be clipped or redacted.</span>
      </span>
    </Banner>
    {admin
      ? <Card headingLevel={2} title="Events" description="Newest first, as returned by this instance. Filters apply to the fetched events.">
        <div className="hm-audit-body" aria-live="polite">
          <Filters filters={view.filters} onFilter={view.onFilter} />
          <Results view={view} />
        </div>
      </Card>
      : <Banner status="warning" title="Not available">{view.denial}</Banner>}
  </div>;
}
