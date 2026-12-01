import React from 'react';
import { Badge, Banner, Button, Collapsible, EmptyState, Link } from '@lesur-ai/hivemind-ui';
import { CopyButton, Loading, text, Time } from './SpacesView.jsx';

// The legacy frame only supplies the invalid-Space state on public routes.
// Space V2 owns the reachable Space detail and Activity presentations.

function ServerMessage({ children }) {
  return <p className="hm-space-server"><span className="hm-space-server-label">Server message</span> <span lang="en">{text(children)}</span></p>;
}

function Failure({ title = "Couldn't load this data", message, retry }) {
  return <Banner status="danger" title={title} actions={retry ? <Button variant="secondary" size="sm" data-action={retry}>Retry</Button> : null}>
    {message ? <ServerMessage>{message}</ServerMessage> : null}
  </Banner>;
}

// ─────────── Frame details and states ───────────

function DetailValue({ item }) {
  if (item.value === null || item.value === undefined || item.value === '') return <span className="hm-space-muted">not recorded</span>;
  return item.timestamp ? <Time value={item.value} /> : <span className="hm-space-code">{text(item.value)}</span>;
}

function MeshReadiness({ mesh }) {
  if (!mesh) return <div id="sdMeshReadiness" />;
  return <div id="sdMeshReadiness" className="hm-space-stack">
    {mesh.loading ? <p className="hm-space-muted">Checking Project Mesh readiness…</p> : null}
    {mesh.error ? <><p className="hm-space-muted">{mesh.error}</p><Button variant="ghost" size="sm" data-action="sd-retry-mesh-readiness">Retry readiness</Button></> : null}
    {mesh.label ? <><Link href={mesh.href} data-mesh-source-action={mesh.action || undefined}>{mesh.label}</Link><p className="hm-space-muted">{mesh.message}</p></> : null}
  </div>;
}

export function SpaceDetails({ details }) {
  return <div className="hm-space-details" data-space-details="">
    <Collapsible title="Space details">
      <div id="sdFrameDetails" className="hm-space-stack">
        <div className="hm-space-identity">
          <span className="hm-space-code">{details.spaceId}</span><CopyButton value={details.spaceId} />
          <p>{details.description || <span className="hm-space-muted">No description</span>}</p>
          {details.permissions.length ? <Badge color="blue">{details.permissions.join(' · ')}</Badge> : null}
        </div>
        <dl className="hm-space-metrics">{details.metrics.map(item => <div key={item.label}>
          <dt>{item.label}</dt>
          <dd>{item.text !== undefined ? <span>{item.text}</span> : <strong className="hm-space-figure">{item.value ?? '—'}</strong>}{item.detail !== undefined ? <span className="hm-space-muted">{item.detail ?? 'not recorded'}</span> : null}</dd>
        </div>)}</dl>
        <dl className="hm-space-meta">{details.meta.map(item => <div key={item.label} data-space-kv=""><dt>{item.label}</dt><dd><DetailValue item={item} /></dd></div>)}</dl>
        {details.helper ? <p className="hm-space-muted">{details.helper}</p> : null}
      </div>
      <MeshReadiness mesh={details.mesh} />
    </Collapsible>
  </div>;
}

// Body of the not-found, unreadable and invalid states, under the frame line.
export function SpaceState({ frame }) {
  if (frame.state === 'loading' && !frame.sections) return <Loading>Loading space…</Loading>;
  if (frame.state === 'not_found') {
    return <EmptyState headingLevel={2} title="Space not found" actions={<Link href="#/spaces">Back to spaces</Link>} />;
  }
  if (frame.state === 'invalid') {
    return <Banner status="danger" title="Invalid space id" actions={<Link href="#/spaces">Back to spaces</Link>} />;
  }
  if (frame.state === 'error') {
    const failure = frame.failure || {};
    if (failure.unavailable) return <Banner status="warning" title="Not available"><p>{text(failure.message)}</p></Banner>;
    return <Failure title={failure.title || "Couldn't load this space"} message={failure.message} retry="sd-refresh-space" />;
  }
  return null;
}
