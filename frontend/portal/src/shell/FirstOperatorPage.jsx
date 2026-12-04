import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Banner, Button, Card, Link, Spinner } from '@lesur-ai/hivemind-ui';
import { FirstOperator } from './FirstOperator.jsx';
import { focusLoginInputBand } from './LocalLogin.jsx';

const READ = '/api/auth17/browser/first-operator';
// The read answers from memory on a healthy server: a long wait is a failure to report, not a blank page.
const READ_TIMEOUT_MS = 8000;

// The one fact the server answers, `{ open: boolean }` and nothing else. Anything else (an error status, another shape,
// no answer in time, no network) is an unavailable status: the form is never shown on a guess (#3323).
async function readOpen(signal) {
  try {
    const response = await fetch(READ, { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.any([signal, AbortSignal.timeout(READ_TIMEOUT_MS)]) });
    const body = response.ok ? await response.json() : null;
    return body && Object.keys(body).length === 1 && typeof body.open === 'boolean' ? body.open : undefined;
  } catch (_) { return undefined; }
}

// The first operator's own page, at its own address and without a session (#3323). The sign-in page no longer
// offers it. The state comes from the server when the page loads and again after a grant, never from this browser.
export function FirstOperatorPage() {
  const [state, setState] = useState('pending');
  const [granted, setGranted] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const retry = useRef(null);
  const outcome = useRef(null);
  const page = useRef(null);
  const previous = useRef(state);
  const retried = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    readOpen(controller.signal).then(open => {
      if (controller.signal.aborted) return;
      setState(open === undefined ? 'unavailable' : open ? 'open' : 'closed');
    });
    return () => controller.abort();
  }, [refresh]);
  // The Retry button and the form leave the page when the state changes. Once the new state is shown, a focus they
  // held goes to what replaced them, never to the body; the first load takes no focus.
  useEffect(() => {
    const was = previous.current;
    previous.current = state;
    if (state === 'pending' || was === state || document.activeElement !== document.body) return;
    if (was !== 'open' && !retried.current) return;
    retried.current = false;
    (state === 'unavailable' ? retry.current : state === 'open' ? page.current?.querySelector('input') : outcome.current)?.focus();
  }, [state]);
  const read = useCallback(() => { retried.current = true; setState('pending'); setRefresh(value => value + 1); }, []);
  // A grant keeps the form on screen until the server has answered again: only its answer closes the page.
  const afterGrant = useCallback(() => { setGranted(true); setRefresh(value => value + 1); }, []);
  const back = <Link href={window.location.pathname} variant="standalone">Back to sign-in</Link>;
  return <main className="hm-cli-login hm-first-operator-page" onPointerDown={focusLoginInputBand}><Card title="Assign the first operator" headingLevel={1}><div ref={page} className="hm-cli-login-body">
    {state === 'pending' && <p role="status"><Spinner decorative size="sm" /> Checking whether first-operator setup is open…</p>}
    {state === 'unavailable' && <Banner status="information" title="Setup status unavailable">Hivemind could not check whether first-operator setup is open, so the form is not shown. Retry in a moment.
      <div><Button ref={retry} type="button" variant="secondary" onClick={read}>Retry</Button></div></Banner>}
    {state === 'open' && <>
      <Banner status="information" title="Provider setup">Sign-in providers are configured by the deployment operator in the OIDC connections file.</Banner>
      <FirstOperator onGranted={afterGrant} />
    </>}
    {state !== 'open' && state !== 'pending' && <div ref={outcome} tabIndex={-1} className="hm-operator-outcome">
      {granted
        ? <Banner status="success" title="Operator granted">Operator grant recorded. Sign in with that account.</Banner>
        : state === 'closed' && <Banner status="information" title="Setup is closed">An operator has already been assigned, so this page no longer offers the form. Sign in to use the Portal.</Banner>}
    </div>}
    {state !== 'pending' && (state === 'closed' || granted) && <p>{back}</p>}
  </div></Card></main>;
}
