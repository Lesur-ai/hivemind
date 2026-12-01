import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Banner, Button, Collapsible, Spinner } from '@lesur-ai/hivemind-ui';
import { FirstOperator } from './FirstOperator.jsx';
import { LocalLogin } from './LocalLogin.jsx';
import { providerName } from './googleSetup.js';
import { rememberDestination } from './portalDestination.js';
import { logout, readBrowserSession, resumeBrowserSession } from './session.js';

const API = '/api/auth17/browser';
// Both startup reads answer from memory on a healthy server, so a long wait is a
// failure to report, not something to hide behind a blank card.
const START_TIMEOUT_MS = 8000;
const BEGIN_TIMEOUT_MS = 15000;

function csrfToken() {
  return document.cookie.split(';').map(value => value.trim())
    .find(value => value.startsWith('__Host-hivemind_csrf='))?.slice('__Host-hivemind_csrf='.length) || '';
}

// The sign-in card only signs in (#1682). A signed-in person's account, security and identity
// administration are routed Portal screens (IdentityScreens.jsx); this card never shows them. It is
// visible only when authentication is actually required, so a session it still finds (a sign-out that
// could not be confirmed, say) offers nothing but its own Sign out.
//
// `generation` changes when the Portal session is replaced or wiped (sign-out, expiry): the
// sign-in state is then read again instead of trusting what this card last saw.
export function HumanLogin({ onIdentity, onExclusiveChange, generation = 0 }) {
  // Providers and the session are independent reads: a slow or pending session never
  // hides an available provider, and a pending read is not a confirmed absence.
  const [providers, setProviders] = useState({ state: 'pending', list: [] });
  const [session, setSession] = useState({ state: 'pending', value: null });
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  // A local sign-in step in progress (a consumed setup access, a displayed seed) holds the page exclusive (#1598).
  const [localBusy, setLocalBusy] = useState(false);
  const [opening, setOpening] = useState(null);
  const openingRetry = useRef(null);
  // Synchronous guard: two clicks can land before the pending state renders.
  const starting = useRef(false);
  const seen = useRef(generation);
  useEffect(() => { onExclusiveChange?.(pending || localBusy || opening !== null); }, [pending, localBusy, opening, onExclusiveChange]);
  useEffect(() => { if (opening === 'unavailable') openingRetry.current?.focus(); }, [opening]);
  useEffect(() => {
    const controller = new AbortController();
    const options = () => ({ credentials: 'same-origin', cache: 'no-store',
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(START_TIMEOUT_MS)]) });
    // Results of a replaced or unmounted effect are dropped: `controller` is aborted by its cleanup.
    const current = () => !controller.signal.aborted;
    // A re-read keeps what is shown (an open First-time setup must not unmount); a retry after a
    // failure shows the pending state again, and a replaced session is never shown while re-read.
    setProviders(previous => previous.state === 'failed' ? { state: 'pending', list: [] } : previous);
    if (seen.current !== generation) { seen.current = generation; setSession({ state: 'pending', value: null }); }
    void fetch(`${API}/providers`, options())
      .then(async response => {
        const list = response.ok ? (await response.json()).providers : null;
        if (current()) setProviders(Array.isArray(list) ? { state: 'ready', list } : { state: 'failed', list: [], status: response.status });
      }).catch(() => { if (current()) setProviders({ state: 'failed', list: [], status: 0 }); });
    void readBrowserSession(controller.signal)
      .then(value => {
        if (!current()) return;
        setSession(previous => value ? { state: 'signed-in', value } : value === null ? { state: 'anonymous', value: null } : { state: 'unknown', value: previous.value });
        if (value !== undefined) onIdentity(!!value);
      });
    return () => controller.abort();
  }, [onIdentity, refresh, generation]);

  const identity = ['signed-in', 'unknown'].includes(session.state) ? session.value : null;

  async function post(path, body = {}) {
    return fetch(`${API}/${path}`, {
      method: 'POST', credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(BEGIN_TIMEOUT_MS),
      headers: { 'Content-Type': 'application/json', 'X-Hivemind-CSRF': csrfToken() }, body: JSON.stringify(body),
    });
  }

  // The same single sign-out as the Portal's: it ends the session and clears every protected view.
  async function signOut(allSessions = false) {
    if (pending) return;
    setPending(true); setError('');
    try {
      await logout({ browserSession: true, allSessions });
    } catch (_) { setError('Your session could not be updated. Sign in again.'); }
    finally { setPending(false); }
  }

  async function beginAuthentication(event) {
    event.preventDefault();
    if (pending || starting.current) return;
    const value = { connection_id: new FormData(event.currentTarget).get('connection_id') };
    starting.current = true;
    setPending(true); setError('');
    try {
      rememberDestination(window.location.hash);
      const response = await post('login', value);
      if (!response.ok) throw new Error();
      const result = await response.json();
      // Top-level navigation follows the pinned provider without relaxing CSP
      // form-action or allowing browser fetches to arbitrary IdP origins.
      window.location.assign(result.redirect);
    } catch (_) {
      setError('Sign-in could not start. Try again or contact your operator.');
      starting.current = false;
      setPending(false);
    }
  }

  const reload = useCallback(() => setRefresh(value => value + 1), []);
  const settled = session.state !== 'pending';
  // The server answering the provider read with an error (not-ready runtime, legacy-only server) means
  // there is no native sign-in to offer. No answer at all (slow, offline) is not that: local sign-in stays
  // available and only the provider list waits, retries or reports itself unavailable (#1598).
  const nativeAbsent = providers.state === 'failed' && providers.status !== 0;
  // A local step under way (a consumed setup access, a displayed seed) is never unmounted by a late provider error.
  const localOffered = !identity && settled && (!nativeAbsent || localBusy);
  const signedInLocally = useCallback(async () => {
    setError('');
    setOpening('pending');
    const verified = await resumeBrowserSession().catch(() => undefined);
    setOpening(verified === undefined ? 'unavailable' : null);
    if (verified === null) setError('Your session has ended. Sign in again.');
  }, []);
  if (opening) return <section aria-label="Sign in" className="hm-shell-login-form">
    {opening === 'pending' ? <p role="status"><Spinner decorative size="sm" /> Opening the Portal…</p>
      : <Banner status="warning" title="Sign-in could not be verified" announce>
        Retry to check your connection and open the Portal.
        <div><Button ref={openingRetry} type="button" variant="secondary" onClick={() => void signedInLocally()}>Retry</Button></div>
      </Banner>}
  </section>;
  if (!identity && !localOffered) {
    // Providers still loading, or failed while the session read is still pending: say so.
    if (providers.state === 'pending' || (providers.state === 'failed' && !settled)) {
      return <section aria-label="Sign in" className="hm-shell-login-form">
        <p role="status" className="hm-shell-muted"><Spinner decorative size="sm" /> Checking sign-in options…</p>
      </section>;
    }
    if (providers.state === 'failed') {
      // A legacy-only server answers here too, so keep this quiet but never silent.
      return <section aria-label="Sign in" className="hm-shell-login-form">
        <Banner status="information" title="Single sign-on status unavailable">Hivemind could not load the sign-in options. Retry in a moment.
          <div><Button type="button" variant="secondary" onClick={reload}>Retry</Button></div></Banner>
      </section>;
    }
  }
  return <section aria-label="Sign in" className="hm-shell-login-form">
    {session.state === 'unknown' && <Banner status="information" title="Sign-in status unavailable">Your sign-in has not been checked. Retry when connected.
      <Button type="button" variant="secondary" onClick={reload}>Retry</Button></Banner>}
    {identity ? <>
      <p>{identity.email}</p>
      <p className="hm-shell-muted">A session is still active in this browser. Sign out to end it, or reload to open the Portal with it.</p>
      <div className="hm-identity-heading"><Button type="button" variant="secondary" disabled={pending} onClick={() => void signOut()}>Sign out</Button><Button type="button" variant="secondary" disabled={pending} onClick={() => void signOut(true)}>Sign out of all sessions</Button></div>
    </> : <>
      {/* Both methods side by side: neither waits for, hides or blocks the other. */}
      {localOffered && <LocalLogin onSignedIn={signedInLocally} onBusyChange={setLocalBusy} />}
      {localOffered && !localBusy && (providers.state !== 'ready' || providers.list.length > 0)
        && <p className="hm-local-divider" role="separator"><span>or sign in with your organization</span></p>}
      {localOffered && !localBusy && providers.state === 'pending' && <p role="status" className="hm-shell-muted"><Spinner decorative size="sm" /> Checking sign-in options…</p>}
      {localOffered && !localBusy && providers.state === 'failed' && <Banner status="information" title="Single sign-on status unavailable">The external sign-in options did not answer. Local sign-in above still works.
        <div><Button type="button" variant="secondary" onClick={reload}>Retry</Button></div></Banner>}
      {!localBusy && providers.list.map(item => <form key={item.connection_id} onSubmit={event => void beginAuthentication(event)}>
        <input type="hidden" name="connection_id" value={item.connection_id} />
        <Button type="submit" variant="primary" fullWidth disabled={pending || localBusy}>{pending ? <><Spinner decorative size="sm" /> Opening {providerName(item.issuer)}…</> : `Continue with ${providerName(item.issuer)}`}</Button>
      </form>)}
    </>}
    {/* One link for everything that exists before the first sign-in: where sign-in providers come from
        and the first operator by email (#1608). A session read still pending is not a settled "not signed
        in", and the setup is mounted once the provider list is known: its default-open state is read at
        mount. #2641: the guided Google setup (#1572) posted to /api/auth17/oidc/install, which the
        authority store refuses by design (#1731: providers come from AUTH_OIDC_CONNECTIONS_FILE), so the
        card names that file instead of offering a form that can only fail. It is the section's primary
        information, so an information Banner (DS "Banner"), as the CLI sign-in page and Identity & Groups show their
        standing notes, not the 12px muted text the DS keeps for metadata. */}
    {!identity && settled && !localBusy && providers.state === 'ready'
      && <Collapsible key="first-time-setup" title="First-time setup" defaultOpen={!providers.list.length}>
        <div className="hm-shell-login-form hm-first-time-setup">
          <Banner status="information" title="Provider setup">Sign-in providers are configured by the deployment operator in the OIDC connections file.</Banner>
          <FirstOperator />
        </div>
      </Collapsible>}
    {error && <Banner status="danger" title="Something went wrong" announce>{error}</Banner>}
  </section>;
}
