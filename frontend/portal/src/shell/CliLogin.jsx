import React, { useEffect, useRef, useState } from 'react';
import { Banner, Button, Card, Spinner } from '@lesur-ai/hivemind-ui';
import { LocalLogin } from './LocalLogin.jsx';
import { providerName } from './googleSetup.js';

const cookie = name => document.cookie.split(';').map(v => v.trim()).find(v => v.startsWith(`${name}=`))?.slice(name.length + 1) || '';

// A fresh, explicit login for one terminal. Never reads/exports the Portal's session.
export function CliLogin({ requestId }) {
  const api = `/api/auth17/cli/request/${requestId}`;
  const [view, setView] = useState(null);
  const [providers, setProviders] = useState(null);
  const [providerError, setProviderError] = useState(false);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [localBusy, setLocalBusy] = useState(false);
  const busy = useRef(false);
  async function call(tail, value, csrfName = '__Host-hivemind_csrf') {
    try {
      const response = await fetch(api + tail, { method: value === undefined ? 'GET' : 'POST', credentials: 'same-origin', cache: 'no-store',
        signal: AbortSignal.timeout(15000), headers: { 'Content-Type': 'application/json', 'X-Hivemind-CLI-CSRF': cookie('__Host-hivemind_cli_csrf'), 'X-Hivemind-CSRF': cookie(csrfName) },
        ...(value === undefined ? {} : { body: JSON.stringify(value) }) });
      return { ok: response.ok, status: response.status, data: await response.json().catch(() => ({})) };
    } catch (_) { return { ok: false, status: 0, data: {} }; }
  }
  async function refresh() {
    const result = await call('');
    if (result.ok) setView(result.data);
    else setError('This terminal sign-in is unavailable or expired. Start login again from the CLI.');
  }
  useEffect(() => {
    void refresh();
    const controller = new AbortController();
    void fetch('/api/auth17/browser/providers', { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]) })
      .then(async response => { const data = response.ok ? await response.json() : null; if (!controller.signal.aborted) { setProviders(Array.isArray(data?.providers) ? data.providers : []); setProviderError(!Array.isArray(data?.providers)); } })
      .catch(() => { if (!controller.signal.aborted) { setProviders([]); setProviderError(true); } });
    return () => controller.abort();
  }, [requestId]);
  async function act(tail, value) {
    if (busy.current) return;
    busy.current = true; setPending(true); setError('');
    try {
      const result = await call(tail, value);
      if (!result.ok) { setError('The request was not confirmed. Check the terminal or start login again.'); return; }
      if (tail === '/login' && typeof result.data.redirect === 'string') window.location.assign(result.data.redirect);
      else if (tail === '/confirm') {
        let target;
        try { target = new URL(result.data.loopback_url); } catch (_) { setError('The local terminal could not be confirmed. Start login again.'); return; }
        if (target.protocol !== 'http:' || target.hostname !== '127.0.0.1' || target.pathname !== '/callback' || target.username || target.password || !target.port) { setError('The local terminal could not be confirmed. Start login again.'); return; }
        setView(previous => ({ ...previous, status: 'approved' }));
        window.location.assign(target.href);
      }
      else await refresh();
    } finally { busy.current = false; setPending(false); }
  }
  return <main className="hm-cli-login"><Card title="Connect your terminal" headingLevel={1}><div className="hm-cli-login-body">
    <p>Sign in with your Hivemind account. The CLI uses your current access rights. Use the browser on the same computer as the CLI.</p>
    {view && <p>Check that your terminal shows this code: <strong className="hm-shell-code">{view.code}</strong></p>}
    {!view && !error && <p role="status"><Spinner decorative size="sm" /> Checking terminal sign-in…</p>}
    {view?.status === 'pending' && <>
      <Banner status="information" title="Only connect a terminal you started">If you did not run the login command, close this page. Sign-in expires after five minutes.</Banner>
      <LocalLogin onSignedIn={refresh} onBusyChange={setLocalBusy} call={(path, value, csrf) => call(`/local/${path}`, value, csrf)} doneLabel="Continue to terminal authorization" />
      {!localBusy && providers === null && <p role="status"><Spinner decorative size="sm" /> Checking organization sign-in…</p>}
      {!localBusy && providerError && <Banner status="information" title="Organization sign-in unavailable">Local sign-in above is still available. Reload to check organization sign-in again.</Banner>}
      {!localBusy && providers?.map(provider => <Button key={provider.connection_id} type="button" variant="secondary" fullWidth disabled={pending}
        onClick={() => void act('/login', { connection_id: provider.connection_id })}>Continue with {providerName(provider.issuer)}</Button>)}
    </>}
    {view?.status === 'authenticated' && <>
      <p>Connect this terminal as <strong>{view.email}</strong>?</p>
      <p>The browser and CLI must be on this computer. After authorization, a local confirmation returns to your terminal. You can sign out the CLI independently.</p>
      <Button type="button" variant="primary" disabled={pending} onClick={() => void act('/confirm', {})}>{pending ? 'Authorizing…' : 'Authorize this terminal'}</Button>
    </>}
    {view?.status === 'approved' && <Banner status="success" title="Terminal authorized">Return to your CLI. You can close this page.</Banner>}
    {error && <Banner status="danger" title="Terminal sign-in not confirmed" announce>{error}</Banner>}
  </div></Card></main>;
}
