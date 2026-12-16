import React, { useEffect, useRef, useState } from 'react';
import {
  AlertDialog, AlertDialogClose, Badge, Banner, Button, EmptyState, Lozenge, Spinner,
} from '@lesur-ai/hivemind-ui';
import { request } from './browserAccess.js';
import { ConfigSection } from './ConfigurationView.jsx';
import { ActionDialog, Records, useStagedOpen } from './access-components.jsx';
import { uuid4 } from './requestId.js';

// #2655: the deployment operator's OAuth clients and hosted Dynamic Client Registration (DCR), for the session's tenant.
// Every change goes through an existing audited Portal action: `oauth-clients` creates a client, `reductions` /
// `client_disable` disables one, `oauth-dcr` replaces the tenant's profile. Each needs a fresh step-up.
const SCREEN = 'oauth-clients';

const PROBLEMS = {
  client_missing: 'Client not found',
  client_disabled: 'Client disabled',
  client_kind: 'Not a static web client',
  callback_mismatch: 'Callback differs from the client',
  resource_mismatch: 'Client for another address',
  scope_invalid: 'Unreadable scope ceiling',
  callback_not_storable: 'Callback Hivemind cannot keep',
  profile_too_large: 'Does not fit in the stored profile',
};
const REASONS = {
  static_clients_disabled: ['warning', 'Static clients are off',
    'The OAuth policy file sets static_clients to false, so no hosted connector can register. That switch stays in the policy file.'],
  no_profile: ['information', 'No profile',
    'Add a profile to let a hosted connector register: create a web client for its exact callback, then add it here.'],
  disabled: ['information', 'Hosted registration is off', 'Add a profile to serve it again.'],
  conflict: ['danger', 'More than one tenant enables it',
    'Hosted registration matches a connector by its callback alone, so none is served. Turn it off in the other tenant.'],
  other_tenant: ['information', 'Another tenant serves hosted registration',
    'Only one tenant can serve it at a time. Turn it off there before adding a profile here.'],
  no_usable_client: ['warning', 'No entry can serve', 'Check the state of each entry below.'],
};
const SCOPES = [{ value: 'hivemind:read hivemind:write', label: 'Read and write' }, { value: 'hivemind:read', label: 'Read only' }];
const KINDS = [{ value: 'web_public', label: 'Web (hosted connector)' }, { value: 'native_public', label: 'Native (local application)' }];
const scopeLabel = scope => scope === 'hivemind:read' ? 'Read only' : scope === 'hivemind:read hivemind:write' ? 'Read and write' : scope;
const when = stamp => typeof stamp === 'string' ? stamp.replace('T', ' ').replace(/\.\d+Z$/, ' UTC') : '';
const callbacks = text => String(text || '').split(/\s+/).filter(Boolean);
const callbackProblem = text => {
  const list = callbacks(text);
  if (!list.length) return '';
  if (list.length > 8) return 'Enter at most 8 callbacks.';
  return list.every(value => /^https:\/\/[!-~]+$/.test(value) || /^http:\/\/(127\.0\.0\.1|\[::1\])(:\d+)?\/[!-~]*$/.test(value))
    ? '' : 'Each callback is an exact HTTPS address (or a loopback address for a native application).';
};

function served(dcr) {
  if (dcr.serving === 'this' && dcr.advertised) return <Lozenge status="success">Served</Lozenge>;
  if (dcr.serving === 'other') return <Lozenge status="neutral">Served by another tenant</Lozenge>;
  if (dcr.state === 'conflict') return <Lozenge status="danger">Conflict</Lozenge>;
  return <Lozenge status="neutral">Not served</Lozenge>;
}

export function OAuthClients({ tenantId, disabled, refreshKey, onBusyChange }) {
  const [view, setView] = useState(null);
  const [notice, setNotice] = useState(null);
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const [confirmation, setConfirmation] = useState(null);
  const [prefill, setPrefill] = useState(null);
  const [adding, setAdding] = useState(false);
  const [more, setMore] = useState({ rows: [], next: null, busy: false, error: '' });
  const shown = useRef(null);
  const active = useRef(null);
  const alive = useRef(true);
  const flight = useRef(false);
  const heading = useRef(null);
  const noticeFocus = useRef(false);
  const list = useRef(null);
  const listFocus = useRef(false);
  const moreButton = useRef(null);
  const moreFocus = useRef(false);
  const staged = useStagedOpen(prefill);

  useEffect(() => {
    const controller = new AbortController();
    active.current = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]);
    void request(SCREEN, undefined, signal).then(current => {
      if (controller.signal.aborted) return;
      if (current.tenant_id !== tenantId) {
        setNotice({ error: true, text: 'The selected tenant changed. Select the tenant again to continue.' });
        return;
      }
      setView(current);
      setMore({ rows: [], next: current.clients_next, busy: false, error: '' });
    }).catch(error => {
      if (!controller.signal.aborted) setNotice({ error: true, text: error.message });
    });
    return () => controller.abort();
  }, [tenantId, refreshKey, reload]);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; onBusyChange(false); };
  }, [onBusyChange]);
  useEffect(() => {
    if (more.busy) return;
    if (moreFocus.current && more.next) { moreFocus.current = false; moreButton.current?.querySelector('button')?.focus(); }
    if (!listFocus.current || more.next) return;
    listFocus.current = false;
    list.current?.focus();
  }, [more]);
  useEffect(() => {
    // After a change the row or button that had focus may be gone: land on the section's status (gate step 3.2).
    if (!noticeFocus.current || busy) return;
    noticeFocus.current = false;
    heading.current?.focus();
  }, [busy, notice, view]);

  // One audited action. `done(outcome)` lets a form dialog stay open on a refusal; otherwise the result is announced.
  async function act(route, body, message, done) {
    if (flight.current || disabled || !view) return;
    const controller = active.current;
    flight.current = true;
    setBusy(true);
    onBusyChange(true);
    setNotice(null);
    try {
      const result = await request('access/actions', { parent_request_id: uuid4(), route, request: body },
        AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]));
      if (controller.signal.aborted) return;
      done?.({ refused: false });
      noticeFocus.current = true;
      setNotice({ text: typeof message === 'function' ? message(result) : message });
      setReload(value => value + 1);
    } catch (error) {
      if (controller.signal.aborted) return;
      let text = error.message;
      if (error.code === 'control_conflict') {
        text = 'This changed in the meantime, or another tenant serves hosted registration, or the entry is already in the profile. Review the refreshed state before trying again.';
      } else if (!error.refused) {
        text = 'The result could not be confirmed. Check the refreshed state before trying again.';
      }
      if (done && error.refused && error.code !== 'control_conflict') { done({ refused: true, message: text }); return; }
      done?.({ refused: false });
      setNotice({ error: true, text });
      if (!error.stepUp) { noticeFocus.current = true; setReload(value => value + 1); }
    } finally {
      flight.current = false;
      if (alive.current) { setBusy(false); onBusyChange(false); }
    }
  }

  // Further client pages (#2655 R1-F2): the list is cut by size; each page continues after the last client shown.
  async function showMore() {
    if (!more.next || more.busy) return;
    const controller = active.current;
    setMore(current => ({ ...current, busy: true, error: '' }));
    try {
      const page = await request(`${SCREEN}?clients_after=${encodeURIComponent(more.next)}`, undefined,
        AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]));
      if (controller.signal.aborted) return;
      // The button goes with the last page: focus moves to the list it extended (gate step 3.2).
      // The button is disabled while the page loads, which drops its focus: give it back when more remain.
      if (!page.clients_next) listFocus.current = true; else moreFocus.current = true;
      setMore(current => ({ rows: [...current.rows, ...page.clients], next: page.clients_next, busy: false, error: '' }));
    } catch (error) {
      if (!controller.signal.aborted) setMore(current => ({ ...current, busy: false, error: error.message }));
    }
  }
  const allClients = view ? [...view.clients, ...more.rows] : [];
  const locked = disabled || busy || !view;
  const dcr = view?.dcr;
  // Every profile change is one server-side operation on the complete stored profile (#2655 round 5): the screen never
  // sends back entries or callbacks it was shown, so what it cut, paged or left out cannot change what is stored.
  // Another tenant's profile is never edited from here. A profile still read from the policy file is first imported,
  // on the server, from the file Core holds.
  const partial = !!dcr?.entries_omitted;
  const ownProfile = dcr && dcr.serving !== 'other';
  const fileMode = ownProfile && dcr.source === 'file';
  const editable = ownProfile && !fileMode;
  const entries = dcr?.entries || [];
  // The server's rule for `add`: an active static web client with exactly one callback the store can keep
  // (printable ASCII, at most 512 characters), not already in the profile.
  const storable = uri => uri.length <= 512 && /^[!-~]+$/.test(uri);
  const candidates = allClients.filter(row => row.status === 'active' && row.registration_mode === 'static' && row.client_kind === 'web_public');
  const eligible = candidates.filter(row => row.redirect_uris.length === 1 && !row.redirect_uris_omitted && storable(row.redirect_uris[0])
    && !entries.some(entry => entry.client_id === row.client_id || entry.redirect_uri === row.redirect_uris[0]));
  const ineligible = candidates.filter(row => !eligible.includes(row) && !entries.some(entry => entry.client_id === row.client_id)).length;
  function profileOp(op, fields, message, done) {
    return act('oauth-dcr', { op, expected_revision: dcr.revision, ...fields }, message, done);
  }
  function confirm(change) { shown.current = change; setConfirmation(change); }
  function createClient(values, done) {
    return act('oauth-clients', { client_kind: values.kind, redirect_uris: callbacks(values.callbacks), scope: values.scope },
      'Client created.', done);
  }
  const createFields = defaults => [
    { name: 'kind', label: 'Kind', default: defaults.kind || 'web_public', options: KINDS },
    { name: 'callbacks', label: 'Exact callback', default: defaults.callbacks || '', maxLength: 4096, validate: callbackProblem,
      description: 'The address the connector returns to after sign-in, character for character. Separate several with spaces.' },
    { name: 'scope', label: 'Scope ceiling', default: 'hivemind:read hivemind:write', options: SCOPES },
  ];
  const ready = values => !!values.kind && !!values.scope && callbacks(values.callbacks).length > 0;

  return <div className="hm-identity-stack hm-oauth-clients">
    <div ref={heading} tabIndex={-1} role="group" aria-label="OAuth clients status" className="hm-identity-stack">
      {notice?.error ? <Banner status="danger" title="OAuth clients" announce>{notice.text}</Banner>
        : notice && <p role="status">{notice.text}</p>}
      {!view && !notice?.error && <p role="status"><Spinner decorative size="sm" /> Loading OAuth clients…</p>}
      {!view && notice?.error && <div><Button onClick={() => { setNotice(null); setReload(value => value + 1); }}>Refresh</Button></div>}
    </div>
    {view && <>
      <ConfigSection title="Hosted registration"
        description="Lets a hosted connector, such as ChatGPT or Mistral, register itself by its callback and use one of this tenant's web clients."
        action={editable && <Button variant="primary" disabled={locked || !eligible.length || !view.static_clients
          || entries.length >= 16} onClick={() => setAdding(true)}>Add profile…</Button>}>
        <div className="hm-identity-inline">{served(dcr)}
          {dcr.source !== 'none' && <Badge>{dcr.source === 'file' ? 'From the policy file' : 'Set in Hivemind'}</Badge>}</div>
        {dcr.file_ignored && <Banner status="warning" title="The policy file's dcr key is ignored">
          Hosted registration is now managed here. Remove the dcr key from the OAuth policy file so that it no longer suggests otherwise.</Banner>}
        {dcr.reason && REASONS[dcr.reason] && <Banner status={REASONS[dcr.reason][0]} title={REASONS[dcr.reason][1]}>
          {REASONS[dcr.reason][2]}</Banner>}
        {fileMode && <Banner status="information" title="Profile read from the policy file">
          Save it to Hivemind to edit it here; the policy file's dcr key is then ignored.</Banner>}
        {entries.length > 0 && <Records title="Hosted registration profile" empty="No profile" rows={entries}
          label={row => row.redirect_uri}
          columns={[['Callback', row => <span className="hm-identity-id">{row.redirect_uri}{row.redirect_uri_truncated ? '…' : ''}</span>],
            ['Client', row => <span className="hm-identity-id">{row.client_id}</span>],
            ['State', row => row.problem ? <Lozenge status="danger">{PROBLEMS[row.problem] || 'Unusable'}</Lozenge>
              : <Lozenge status="success">Usable</Lozenge>]]}
          menu={editable ? row => [{ label: 'Remove…', danger: true, disabled: locked, onClick: () => confirm({
            title: 'Remove this profile entry?', action: 'Remove entry',
            description: `A connector that returns to ${row.redirect_uri}${row.redirect_uri_truncated ? '…' : ''} can no longer register. Connections it already made keep working until you disable its client. Only this entry changes.`,
            apply: () => profileOp('remove', { client_id: row.client_id }, 'Profile entry removed.'),
          }) }] : undefined} />}
        {partial && <Banner status="warning" title="Profile not shown in full">
          {`${dcr.entries_omitted} profile entr${dcr.entries_omitted > 1 ? 'ies are' : 'y is'} not shown at this deployment's response size. Adding or removing an entry still changes only that entry.`}</Banner>}
        {fileMode && !dcr.import_preview && <p className="hm-identity-muted">Saving this profile to Hivemind needs a larger
          response size than this deployment allows here.</p>}
        {fileMode && dcr.import_preview && <div className="hm-identity-actions">
          <Button disabled={locked} onClick={() => confirm({
            title: dcr.import_left_out ? 'Save the usable entries to Hivemind?' : 'Save the profile to Hivemind?',
            action: dcr.import_left_out ? 'Save usable entries' : 'Save to Hivemind',
            description: `${dcr.import_left_out ? `${dcr.import_left_out} entr${dcr.import_left_out > 1 ? 'ies' : 'y'} Hivemind cannot keep or use (marked here) will be left out and will stop being served. ` : ''}From then on Hivemind serves hosted registration from what it stores; the policy file's dcr key is ignored and this cannot be undone from here. If the file or its clients change before you confirm, nothing is saved.`,
            apply: () => profileOp('import', { preview: dcr.import_preview }, result => result.left_out?.length
              ? `Profile saved to Hivemind; ${result.left_out.length} entr${result.left_out.length > 1 ? 'ies were' : 'y was'} left out.` : 'Profile saved to Hivemind.'),
          })}>{dcr.import_left_out ? 'Save usable entries to Hivemind…' : 'Save to Hivemind…'}</Button></div>}
        {ownProfile && (entries.length > 0 || partial) && <div className="hm-identity-actions">
          <Button disabled={locked} onClick={() => confirm({
            title: 'Turn off hosted registration?', action: 'Turn off',
            description: 'No hosted connector can register until you add a profile again. Connections already made keep working until you disable their client.',
            apply: () => profileOp('off', {}, 'Hosted registration turned off.'),
          })}>Turn off hosted registration…</Button></div>}
      </ConfigSection>

      <ConfigSection title="Refused registrations"
        description="Hosted connectors refused since Core last started, with the callback each one sent. Create a web client for that exact callback, then add it to the profile.">
        {view.refused_registrations.length || view.refused_registrations_omitted ? view.refused_registrations.length > 0 && <Records title="Refused registrations" empty="No refused registration"
          rows={view.refused_registrations} label={row => row.redirect_uris[0] || row.client_name || 'Refused registration'}
          columns={[['Callback sent', row => row.redirect_uris.length ? row.redirect_uris.map(uri =>
              <span key={uri} className="hm-identity-id">{uri}</span>)
              : <span className="hm-identity-muted">None readable</span>],
            ['Connector', row => <span>{row.client_name || 'Unnamed'}{row.user_agent && <span className="hm-identity-id">{row.user_agent}</span>}</span>],
            ['Refusal', row => <Badge>{row.error === 'invalid_redirect_uri' ? 'Unknown callback' : 'Unsupported request'}</Badge>],
            ['Last seen', row => <span>{when(row.last_seen)}{row.count > 1 && <span className="hm-identity-muted"> · {row.count} times</span>}</span>]]}
          menu={row => row.redirect_uris.length === 1 ? [{ label: 'Create client for this callback…', disabled: locked || !view.static_clients,
            onClick: () => setPrefill({ callbacks: row.redirect_uris[0], kind: 'web_public' }) }] : 'No single callback'} />
          : <EmptyState headingLevel={3} title="No refused registration"
            description="Hivemind keeps the last 16 refusals until Core restarts. A connector is refused only while hosted registration is served." />}
        {view.refused_registrations_omitted > 0 && <p className="hm-identity-muted">
          {`${view.refused_registrations_omitted} ${view.refused_registrations.length ? 'older ' : ''}refusal${view.refused_registrations_omitted > 1 ? 's are' : ' is'} not shown: this screen keeps its answer within the Portal's read size.`}</p>}
      </ConfigSection>

      <ConfigSection title="Clients" description="Applications that connect to this tenant through OAuth. They are public clients: there is no secret to show."
        action={<ActionDialog title="Create client" primary busy={locked || !view.static_clients} resetOnClose fields={createFields({})}
          description="Creates a static client with exact callbacks. Hosted connectors need a web client."
          canSubmit={ready} onSubmit={createClient} />}>
        {!view.static_clients && <Banner status="warning" title="Static clients are off">
          The OAuth policy file sets static_clients to false, so no static client can be created.</Banner>}
        {view.clients_hidden > 0 && <Banner status="warning" title="Clients not shown">
          {`${view.clients_hidden} client${view.clients_hidden > 1 ? 's are' : ' is'} not shown at this deployment's response size.`}</Banner>}
        {!view.clients_hidden && <div ref={list} tabIndex={-1} role="group" aria-label="OAuth clients list" className="hm-identity-stack">
        <Records title="OAuth clients" empty="No OAuth client" rows={allClients} label={row => row.document_uri || row.client_id}
          columns={[['Client', row => <span className="hm-identity-stack hm-oauth-client">
              {row.document_uri ? <span className="hm-identity-id hm-oauth-callback">{row.document_uri}{row.document_uri_truncated ? '…' : ''}</span>
                : row.redirect_uris.map(uri => <span key={uri} className="hm-identity-id hm-oauth-callback">{uri}</span>)}
              {row.redirect_uris_omitted > 0 && <span className="hm-identity-muted">{row.redirect_uris_omitted} more
                callback{row.redirect_uris_omitted > 1 ? 's' : ''} not shown</span>}
              <span className="hm-identity-muted">{row.document_uri ? 'Callbacks from its document' : `Client ID ${row.client_id}`}</span></span>],
            ['Kind', row => <span className="hm-identity-inline"><Badge>{row.registration_mode === 'cimd' ? 'Metadata document' : 'Static'}</Badge>
              <Badge>{row.client_kind === 'web_public' ? 'Web' : 'Native'}</Badge></span>],
            ['Scope ceiling', row => scopeLabel(row.scope)],
            ['Status', row => <Lozenge status={row.status === 'active' ? 'success' : 'neutral'}>{row.status === 'active' ? 'Active' : 'Disabled'}</Lozenge>]]}
          menu={row => row.status === 'active' ? [{ label: 'Disable…', danger: true, disabled: locked, onClick: () => confirm({
            title: 'Disable this client?', action: 'Disable client',
            description: 'Its connections stop at once: their grants, refresh tokens and access tokens are revoked. A disabled client cannot be enabled again.',
            apply: () => void act('reductions', { tag: 'client_disable', client_id: row.client_id }, 'Client disabled.'),
          }) }] : 'Disabled'} />
        </div>}
        {more.error && <Banner status="danger" title="More clients could not be read" announce>{more.error}</Banner>}
        {more.next && <div ref={moreButton} className="hm-identity-actions"><Button disabled={more.busy} onClick={() => void showMore()}>
          {more.busy ? <><Spinner decorative size="sm" /> Loading…</> : 'Show more clients'}</Button></div>}
      </ConfigSection>

      <ActionDialog title="Add profile" open={adding} onOpenChange={setAdding} busy={locked} resetOnClose
        description={`Choose an active web client of this tenant. A connector that registers with its callback receives this client.${ineligible
          ? ` ${ineligible} other web client${ineligible > 1 ? 's are' : ' is'} not listed: a profile entry needs exactly one callback of printable characters, at most 512.` : ''}`}
        fields={[{ name: 'client', label: 'Client and callback', options: eligible.map(row => ({
          value: row.client_id, label: `${row.redirect_uris[0]} — ${row.client_id}` })) }]}
        canSubmit={values => !!values.client}
        onSubmit={(values, done) => {
          return profileOp('add', { client_id: values.client }, 'Profile entry added.', done);
        }} />
      {staged.shown && <React.Fragment key={staged.instance}>
        <ActionDialog title="Create client" open={staged.open} onOpenChange={open => { if (!open) setPrefill(null); }} busy={locked}
          fields={createFields(staged.shown)} description="Creates a static web client for the callback the connector sent."
          canSubmit={ready} onSubmit={createClient} />
      </React.Fragment>}
    </>}
    <AlertDialog open={!!confirmation} title={shown.current?.title || 'Confirm change'}
      description={shown.current?.description || ''} onOpenChange={open => { if (!open) setConfirmation(null); }}
      footer={<><AlertDialogClose>Cancel</AlertDialogClose>
        <AlertDialogClose variant="danger" disabled={locked || !confirmation} onClick={() => confirmation?.apply()}>
          {shown.current?.action || 'Confirm'}</AlertDialogClose></>} />
  </div>;
}
