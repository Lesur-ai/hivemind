import React, { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import { Banner, Button, Card, Lozenge, Spinner } from '@lesur-ai/hivemind-ui';
import { IdentityAccess, SCREEN_TITLES, bindSessionCsrf, csrf, unbindSessionCsrf } from './IdentityAccess.jsx';
import { LocalSecurity } from './LocalSecurity.jsx';
import { useTenantSwitch } from './Tenants.jsx';
import { providerName } from './googleSetup.js';
import { router } from './legacy.js';
import { logout, reconcileSessionNow } from './session.js';
import './identity.css';

// Account (`#/account`), Identity & Groups (`#/identity`) and Tenants (`#/operator/tenants`, #2189) as routed screens of the shell (#1682).
// The sign-in overlay only signs in: everything a signed-in person does with their account lives here,
// inside the normal chrome. Both screens read the same browser-session routes the overlay used; no new
// API, and no token or secret is kept in storage.

const API = '/api/auth17/browser';
// Both reads answer from memory on a healthy server, so a long wait is a failure to report.
const READ_TIMEOUT_MS = 8000;

// Access is "granted" only on positive evidence from the access view, never inferred from the absence of
// a refusal. A person with nothing to open is not a failed sign-in: say so, and who can fix it.
const hasAccess = view => !!view && !!(view.operator || view.spaces?.length || view.projects?.length || view.personal_spaces?.length);

// The non-secret ID of an unconfirmed operation outlives a route change (and the screen that raised it),
// but never the person: it is dropped as soon as another session or another user is in charge.
let unconfirmedOperation = { owner: '', id: null };

function useUnconfirmed(owner) {
  const [, rerender] = useReducer(count => count + 1, 0);
  const update = useCallback(next => {
    unconfirmedOperation = { owner, id: next || null };
    rerender();
  }, [owner]);
  // Read at render, not at mount: the owner is only known once the session has been read.
  return [unconfirmedOperation.owner === owner ? unconfirmedOperation.id : null, update];
}

// The session and the provider list are independent reads: a slow provider list never hides the account.
function useAccountRead(generation, revision) {
  const [read, setRead] = useState({ state: 'pending', session: null, providers: [] });
  useEffect(() => {
    const controller = new AbortController();
    const options = () => ({ credentials: 'same-origin', cache: 'no-store',
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(READ_TIMEOUT_MS)]) });
    const current = () => !controller.signal.aborted;
    setRead(previous => ({ ...previous, state: 'pending' }));
    // R8: taken before the read, so a cookie rotated meanwhile can only make later writes refused, never misapplied.
    const token = csrf();
    void reconcileSessionNow().then(session => {
      if (!current()) return;
      if (session) bindSessionCsrf(token);
      setRead(previous => ({ ...previous, state: session ? 'ready' : 'unavailable', session: session ?? null }));
    }).catch(() => { if (current()) setRead(previous => ({ ...previous, state: 'unavailable', session: null })); });
    void fetch(`${API}/providers`, options()).then(async response => {
      const list = response.ok ? (await response.json()).providers : null;
      if (current()) setRead(previous => ({ ...previous, providers: Array.isArray(list) ? list : [] }));
    }).catch(() => { /* The provider name is a label only. */ });
    return () => controller.abort();
  }, [generation, revision]);
  return read;
}

// The person at a glance, above every Account tab: who, how they signed in, where, and whether anything is
// shared with them yet. Access is "granted" only on positive evidence from the access view.
function Summary({ session, provider, access }) {
  const granted = hasAccess(access);
  const localIdentity = session.email_authority === 'local';
  return <Card className="hm-account-summary"><div className="hm-account-summary-body">
    <div className="hm-account-identity">
      <p className="hm-account-email">{session.email}</p>
      <p className="hm-shell-muted">{provider ? `Signed in with ${providerName(provider.issuer)}.` : localIdentity ? 'Signed in with your password and authenticator.' : 'Signed in.'}
        {session.tenant_name ? ` Tenant: ${session.tenant_name}.` : ''}</p>
      {/* #1592: one sign-in carries the current operator grant; there is no separate operator mode to activate. */}
      {session.operator_scope === 'deployment_operator' && <p className="hm-shell-muted">You can use your deployment operator rights in this session.</p>}
    </div>
    <div className="hm-identity-status" role="group" aria-label="Status">
      {localIdentity ? <Lozenge status="success">Local sign-in</Lozenge> : <>
        <Lozenge status="success">Provider configured</Lozenge>
        <Lozenge status="success">Sign-in tested</Lozenge></>}
      <Lozenge status={!access ? 'neutral' : granted ? 'success' : 'warning'}>{!access ? 'Access checking' : granted ? 'Access granted' : 'No access granted'}</Lozenge>
    </div>
  </div>
    {access && !granted && <Banner status="information" title="You are signed in, but have no access yet">
      Your sign-in worked. No space or project has been shared with {session.email} yet. Ask your Hivemind operator to grant access, then reload this page.</Banner>}
  </Card>;
}

// Where this account's email comes from. 1.7.0 has no self-service email change (#1727, pilot B.6): an
// operator edits it, and a provider sign-in updates it from the verified address of the bound account.
function emailSource(session, providerLabel) {
  if (session.email_authority === 'local') return 'This email identifies your local sign-in. A deployment operator can change it.';
  if (session.email_authority === 'scim') return 'Your email is managed by your directory. Change it in your organization’s identity provider. This profile follows the directory update.';
  return `When you sign in, Hivemind updates this email from the verified address ${providerLabel} reports for your account. To change it, change it with ${providerLabel}, or ask a deployment operator.`;
}

// Security, grouped by sign-in method, local factors and session termination. The local factor steps keep
// their own sequence (LocalSecurity); this panel stays mounted across tab changes (see IdentityAccess).
// `blocked`: an exclusive operation outside this panel (identity change, secret, tenant switch, sign-out).
function Security({ session, provider, access, busy, blocked, onBusyChange, onSessionChange, onSignOut }) {
  const localIdentity = session.email_authority === 'local';
  const ownUser = access?.users?.find(user => user.user_id === session.user_id);
  const providerLabel = providerName(provider?.issuer || session.email_verifier || window.location.origin);
  const methods = [
    ...(!localIdentity || ownUser?.sign_in?.external ? [`Identity provider${localIdentity ? '' : ` (${providerLabel})`}`] : []),
    ...(localIdentity || ownUser?.sign_in?.local === 'active' ? ['Password and authenticator'] : []),
  ];
  return <div className="hm-account-security">
    <Card headingLevel={2} title="Sign-in" description="How this account signs in, and where its email comes from.">
      <div className="hm-account-section"><dl className="hm-account-facts">
        <div><dt>Email</dt><dd>{session.email}</dd></div>
        <div><dt>This session</dt><dd>{localIdentity ? 'Password and authenticator' : `Identity provider (${providerLabel})`}</dd></div>
        <div><dt>Sign-in methods</dt><dd>{methods.join(' · ')}</dd></div>
      </dl>
      <p className="hm-shell-muted">{emailSource(session, providerLabel)}</p></div>
    </Card>
    {ownUser?.sign_in?.local === 'active' && <LocalSecurity email={session.email} onExclusiveChange={onBusyChange} onSessionChange={onSessionChange} blocked={blocked} />}
    <Card headingLevel={2} title="Sessions" description="Ends every Portal session of this account, including this one. Agent credentials and stored work are not affected.">
      <div><Button type="button" variant="secondary" disabled={busy} onClick={() => onSignOut(true)}>Sign out of all sessions</Button></div>
    </Card>
  </div>;
}

// `view` is what views-identity.js publishes for the route: the container, the scope and the tab.
export function IdentityScreen({ view, sessionKey, generation }) {
  const [revision, setRevision] = useState(0);
  const read = useAccountRead(generation, revision);
  const retrying = useRef(false);
  const retryButton = useRef(null);
  useEffect(() => {
    if (!retrying.current || read.state === 'pending') return;
    retrying.current = false;
    const target = read.session ? document.getElementById('content') : retryButton.current;
    target?.focus({ preventScroll: true });
  }, [read]);
  const [access, setAccess] = useState(null);
  const [exclusive, setExclusive] = useState(false);
  const [securityBusy, setSecurityBusy] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const [error, setError] = useState('');
  // A tab change is a history entry, not a new route: the open screen keeps its state (an unconfirmed
  // request stays retryable). Back and forward re-dispatch the route from the fragment.
  const [tab, setTab] = useState(view.tab);
  useEffect(() => { setTab(view.tab); }, [view]);
  const selectTab = value => { setTab(value); router.record(`/${view.scope}/${value}`); };
  const session = read.session;
  // R1-F1: while a security step holds a one-time display (recovery codes, authenticator seed), leaving the
  // screen would lose it for good. In-app links and Refresh are held until the step is finished; the notice says why.
  const [held, setHeld] = useState(false);
  useEffect(() => {
    if (!securityBusy) { setHeld(false); return undefined; }
    const guard = event => {
      // In-app links and the shell's Refresh, which re-dispatches the route and so rebuilds this screen.
      const link = event.target instanceof Element ? event.target.closest('a[href^="#/"], #portalRefresh') : null;
      if (!link) return;
      event.preventDefault(); event.stopPropagation(); setHeld(true);
    };
    document.addEventListener('click', guard, true);
    return () => document.removeEventListener('click', guard, true);
  }, [securityBusy]);
  const [unconfirmed, setUnconfirmed] = useUnconfirmed(`${sessionKey}:${session?.user_id || ''}`);
  // #1740 R9: a confirmed security change replaced this tab's session (which may name no tenant, or another
  // tab may have switched it since). Writes stay refused until the session is read again, once the step that
  // may still show recovery codes has closed; a session in another tenant remounts the access client.
  const [rotated, setRotated] = useState(false);
  const sessionChanged = useCallback(() => { unbindSessionCsrf(); setRotated(true); }, []);
  useEffect(() => {
    if (!rotated || securityBusy) return;
    setRotated(false); setRevision(value => value + 1);
  }, [rotated, securityBusy]);
  // R4-1: read here too, so a security step never starts in the paint before the access client reports it.
  const tenantSwitch = useTenantSwitch();
  const account = view.scope === 'account';

  // The same single sign-out as the Portal's: it ends the session and clears every protected view.
  async function signOut(allSessions = false) {
    if (signingOut) return;
    setSigningOut(true); setError('');
    try { await logout({ browserSession: true, allSessions }); }
    catch (_) { setError('Your session could not be updated. Sign in again.'); setSigningOut(false); }
  }

  if (read.state === 'pending' && !session) return <section className="hm-identity-access" aria-label={SCREEN_TITLES[view.scope]}>
    <p role="status"><Spinner decorative size="sm" /> Loading your current access…</p>
  </section>;
  if (!session) return <section className="hm-identity-access" aria-label={SCREEN_TITLES[view.scope]}>
    <Banner status="warning" title="Sign-in could not be verified" announce>
      Retry to verify your connection.
      <div><Button ref={retryButton} type="button" variant="secondary" onClick={() => {
        retrying.current = true;
        setRevision(value => value + 1);
      }}>Retry</Button></div>
    </Banner>
  </section>;

  const provider = read.providers.find(item => item.connection_id === session.connection_id);
  return <>
    <IdentityAccess scope={view.scope} tab={tab} onTab={selectTab} key={`${session.user_id}:${session.tenant_id ?? ''}`} identity={session} onAccess={setAccess}
      onExclusiveChange={setExclusive} held={securityBusy || signingOut} unconfirmed={unconfirmed} onUnconfirmedChange={setUnconfirmed} onSignOut={() => void signOut()}
      summary={account ? <Summary session={session} provider={provider} access={access} /> : null}
      securityPanel={account ? <Security session={session} provider={provider} access={access} busy={exclusive || tenantSwitch.pending || securityBusy || signingOut} blocked={exclusive || tenantSwitch.pending || signingOut} onBusyChange={setSecurityBusy} onSessionChange={sessionChanged} onSignOut={signOut} /> : null} />
    {held && <Banner status="information" title="Finish this step first" announce>A security step is in progress and may show a one-time code. Finish or cancel it before leaving this screen.</Banner>}
    {tenantSwitch.held && <Banner status="information" title="Switching tenant" announce>The tenant switch is not finished. This page reloads on the new session as soon as it is; until then you stay on this screen.</Banner>}
    {error && <Banner status="danger" title="Sign-out" announce>{error}</Banner>}
  </>;
}
