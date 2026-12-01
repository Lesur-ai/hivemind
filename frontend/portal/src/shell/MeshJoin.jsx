import React, { useRef } from 'react';
import { Banner, Breadcrumb, Button, Card, Checkbox, Field, Lozenge, Spinner, Textarea } from '@lesur-ai/hivemind-ui';
import './mesh-join.css';

// Compatibility inputs belong to the existing controller. Public DS Checkbox
// owns the visible control; only its boolean action is forwarded. The copied
// presentation snapshot mirrors retry-scope locking back into the DS control.
function ControllerCheckbox({ id, label, checked = false, disabled = false }) {
  const input = useRef(null);
  return <div data-mesh-control={id}>
    <input ref={input} id={id} type="checkbox" hidden aria-hidden="true" tabIndex={-1} />
    <Checkbox label={label} checked={checked} disabled={disabled} onCheckedChange={next => {
      if (!input.current || input.current.disabled) return;
      input.current.checked = next;
      input.current.dispatchEvent(new Event('change', { bubbles: true }));
    }} />
  </div>;
}

function Diagnostic({ id }) {
  // The controller owns this text and hidden state. Keep React out of that
  // subtree during preview/toolbar updates, including partial-creation errors.
  return <div className="hm-mesh-diagnostic"><Banner status="danger" title="Join needs your attention">
    <p id={id} role="alert" hidden />
  </Banner></div>;
}

// Join presentation (#1206). The existing controller binds these native
// controls after the synchronous portal commit and owns every request, flag,
// diagnostic and observation step. React never parses the invitation code.
export function MeshJoin({ view }) {
  const back = view.returnToSpaceId;
  const summary = view.summary;
  const preview = summary?.preview;
  const expiry = preview ? window.fmtTimestamp(new Date(preview.expires_at_ms).toISOString()) : null;
  return <div className="hm-mesh-join" data-mesh-join="react">
    <Breadcrumb items={[{ label: back ? `Back to ${back}` : 'Back to Project Mesh',
      href: back ? `#/mesh/${encodeURIComponent(back)}` : '#/mesh' }, { label: 'Join a shared space' }]} />
    <header className="hm-mesh-heading"><h1 id="meshJoinPageHeading" tabIndex={-1}>Join a shared space</h1></header>
    <div className="mesh-join-layout">
      <Card title={view.phase === 'form' ? 'Review invitation' : view.phase === 'watch' ? undefined : 'Invitation'} headingLevel={2}>
        {view.phase === 'loading' ? <div role="status" className="hm-mesh-loading"><Spinner decorative size="sm" /> Loading Mesh status…</div> : null}
        {view.phase === 'unavailable' ? <Banner status="warning" announce title="Join is unavailable">{view.message}</Banner> : null}
        {view.phase === 'form' ? <div className="hm-mesh-fields">
          <Field label="Invitation code" description="Paste the invitation code from the other administrator. Its signed space cannot be changed here.">
            <Textarea id="meshAccCode" minRows={4} autoComplete="off" spellCheck={false}
              placeholder="Paste the invitation code from the other administrator" />
          </Field>
          <div id="meshJoinSummary" aria-live="polite">
            {summary?.error ? <Banner status="danger" title="Invitation could not be validated"><span role="alert">{String(summary.error)}</span></Banner>
              : preview ? <div className="mesh-join-summary">
                <div><Lozenge status="information">Server-validated invitation</Lozenge></div>
                <dl className="hm-mesh-summary">
                  <div><dt>Source instance</dt><dd>{preview.source_fingerprint}</dd></div>
                  <div><dt>Source endpoint</dt><dd>{preview.source_endpoint}</dd></div>
                  <div><dt>Space</dt><dd>{preview.space_id}</dd></div>
                  <div><dt>Expires</dt><dd><time dateTime={new Date(preview.expires_at_ms).toISOString()} title={expiry.title}>{expiry.text} {expiry.zone}</time></dd></div>
                </dl>
                <p>{preview.reason}</p>
              </div> : <p className="hm-mesh-muted">{summary?.pending ? 'Checking the invitation with this server…'
                : 'Paste the code to review its source, space and expiry before accepting.'}</p>}
          </div>
          <ControllerCheckbox id="meshAccCommit" checked={summary?.commitChecked}
            disabled={summary?.commitDisabled} label="Request commit scope (in addition to read)" />
          <p>Before accepting, stop every same-space agent, direct writer, consolidation, repair, restore, garbage-collection, and maintenance job. This attestation is an operational precondition; it does not coordinate another running process.</p>
          <ControllerCheckbox id="meshAccQuiesced" checked={summary?.quiescedChecked}
            label="I confirm that every same-space writer and maintenance job is quiesced." />
          <Diagnostic id="meshAccErr" />
          <div className="hm-mesh-actions"><Button id="meshAccSubmit" variant="primary" disabled={summary?.disabled ?? true}>{summary?.buttonLabel || 'Accept'}</Button></div>
        </div> : null}
        {view.phase === 'watch' ? <div id="meshJoinWait" className="hm-mesh-fields">
          <h2 id="meshJoinStateHeading" tabIndex={-1}>Pairing approval and enrollment</h2>
          <p>Joining space <strong>{view.spaceId}</strong> from the source instance <span className="hm-shell-code">{view.fingerprint}</span>. Its administrator approves the pairing.</p>
          <ol className="hm-mesh-steps">
            <li id="meshJoinAccepted">Invitation: accepted</li>
            <li id="meshJoinApproval">Approval: waiting</li>
            <li id="meshJoinImport">Snapshot import: not started</li>
            <li id="meshJoinAcks">Acknowledgements: not started</li>
          </ol>
          <p id="meshJoinStatus" role="status" aria-live="polite">Checking every 30 seconds for up to 15 minutes while this page is open.</p>
          <div className="hm-mesh-actions"><Button id="meshJoinCheckNow" variant="secondary">Check now</Button></div>
          <p id="meshJoinHint">Return to Project Mesh at any time. The pairing stays in Needs your attention, where Complete enrollment remains available.</p>
          <Diagnostic id="meshJoinErr" />
        </div> : null}
      </Card>
      <aside aria-label="What happens next"><Card title="What happens next" headingLevel={2}>
        <div className="hm-mesh-fields"><ol className="hm-mesh-steps"><li>You accept the signed invitation for its target space.</li>
          <li>The other administrator approves the pairing.</li>
          <li>This instance imports the snapshot and completes enrollment.</li></ol>
        <p>The signed invitation determines the target. This page reviews the server’s current preview before you accept.</p></div>
      </Card></aside>
    </div>
  </div>;
}
