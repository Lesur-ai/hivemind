import React, { useCallback, useRef, useState } from 'react';
import { Banner, Link } from '@lesur-ai/hivemind-ui';
import { LocalLogin, focusLoginInputBand } from './LocalLogin.jsx';
import { store } from './session.js';

function returnTarget(continuation) {
  const prefix = '/oauth/authorize?';
  // Match browser.py's MAX_RETURN and decode only the fragment's outer encoding.
  // The opaque query is validated again by the OAuth server on return.
  const maxReturn = 2982;
  if (continuation.length > maxReturn * 3) return null;
  try {
    const target = decodeURIComponent(continuation);
    if (target.startsWith(prefix) && target.length > prefix.length && target.length <= maxReturn
        && !/[^!-~]|[\\#]/.test(target)) return target;
  } catch (_) { /* Invalid percent encoding is not a continuation. */ }
  return null;
}

export function OAuthLocalLogin({ continuation }) {
  const [localBusy, setLocalBusy] = useState(false);
  const panel = useRef(null);
  const focusStep = useCallback(pending => {
    const node = panel.current;
    const active = document.activeElement;
    if (pending && node?.contains(active) && !active?.matches(':disabled')) return;
    // Each completed submission can replace or temporarily disable its trigger.
    // Keep a visible keyboard target even on the recovery-code screen.
    (node?.querySelector('form input:not(:disabled), section[aria-label="Recovery codes"] button:not(:disabled)')
      ?? node?.querySelector('h1'))?.focus();
  }, []);
  const target = returnTarget(continuation);
  const mark = store.get().theme === 'dark' ? 'hivemind-mark-dark.svg' : 'hivemind-mark.svg';
  return <main ref={panel} className="hm-shell-login-panel hm-oauth-local-login" aria-labelledby="oauth-login-title"
    onPointerDown={focusLoginInputBand}>
    <div className="hm-shell-login-brand">
      <img src={`/static/img/${mark}`} alt="" height={56} width={56} />
      <span className="hm-shell-wordmark">hivemind</span>
    </div>
    <h1 id="oauth-login-title" className="hm-shell-login-title" tabIndex={-1}>Sign in to connect</h1>
    {target ? <>
      <LocalLogin onSignedIn={() => window.location.replace(target)} onBusyChange={setLocalBusy}
        doneLabel="Continue to authorization" onStepChange={focusStep} />
      {!localBusy && <div className="hm-server-page-links"><Link href={target} variant="standalone">Back to connection request</Link></div>}
    </> : <Banner status="danger" title="Invalid connection request">Return to your application and start again.</Banner>}
  </main>;
}
