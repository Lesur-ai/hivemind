import React, { useEffect, useRef, useState } from 'react';
import { Banner, Button, Field, Input, Spinner } from '@lesur-ai/hivemind-ui';
import { CodeStep, RecoveryCodes, SetupStep } from './LocalFactor.jsx';
import { PENDING_CSRF, cleanCode, failureMessage, localCall } from './localAuth.js';

// The transparent 44px pointer region surrounds the painted DS input.
export function focusLoginInputBand(event) {
  if (event.target.dataset?.slot !== 'input-control') return;
  const input = event.target.querySelector('input');
  if (!input || input.disabled) return;
  event.preventDefault();
  input.focus();
}

// Local sign-in and first use. Independent of every external provider: it never reads the provider list
// and a slow or failing provider cannot hide or block it. One login with two factors; the browser session
// is issued only when the code is accepted, so there is no "signed in but not yet operator" state.
// `onSignedIn` runs when the person may enter the Portal (after recovery codes are saved on first use).
export function LocalLogin({ onSignedIn, onBusyChange, call = localCall, doneLabel = "Open the Portal", onStepChange }) {
  const [view, setView] = useState({ name: 'signin' });
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [recovery, setRecovery] = useState(false);
  const busy = useRef(false);
  useEffect(() => { onBusyChange?.(pending || view.name !== 'signin'); }, [pending, view.name, onBusyChange]);
  useEffect(() => () => { onBusyChange?.(false); }, [onBusyChange]);
  useEffect(() => { onStepChange?.(pending); }, [onStepChange, pending, view.name, recovery]);

  async function run(task) {
    if (busy.current) return;
    busy.current = true; setPending(true); setError('');
    try { await task(); } finally { busy.current = false; setPending(false); }
  }
  const restart = () => { setError(''); setRecovery(false); setView({ name: 'signin' }); };

  function signIn(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const email = String(new FormData(form).get('email') ?? '').trim();
    const password = String(new FormData(form).get('password') ?? '');
    void run(async () => {
      const result = await call('start', { email, password });
      form.elements.password.value = '';
      if (result.ok && result.data.stage === 'totp') setView({ name: 'code', email });
      else setError(failureMessage(result, 'signin'));
    });
  }

  function enroll(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const access = cleanCode(data.get('access')), password = String(data.get('password') ?? '');
    if (password !== String(data.get('confirm') ?? '')) { setError('The two passwords differ. Type the same password twice.'); return; }
    void run(async () => {
      const result = await call('enroll', { access, password });
      form.elements.password.value = ''; form.elements.confirm.value = '';
      if (result.ok && result.data.stage === 'enroll') { form.elements.access.value = ''; setView({ name: 'setup', seed: result.data.seed, uri: result.data.uri, first: true }); }
      else setError(failureMessage(result, 'enroll'));
    });
  }

  function confirmCode(code) {
    void run(async () => {
      const result = await call('finish', { code }, PENDING_CSRF);
      if (!result.ok) { setError(failureMessage(result, 'code')); return; }
      // A recovery code consumed the old authenticator: the server hands back a new enrollment.
      if (result.data.stage === 'enroll') { setRecovery(false); setView({ name: 'setup', seed: result.data.seed, uri: result.data.uri, first: false }); return; }
      if (result.data.status !== 'ok') { setError(failureMessage({ status: 403, data: {} }, 'code')); return; }
      if (result.data.recovery_codes?.length) setView({ name: 'recovery', codes: result.data.recovery_codes });
      else onSignedIn();
    });
  }

  if (view.name === 'recovery') return <RecoveryCodes codes={view.codes} onDone={onSignedIn} doneLabel={doneLabel} />;
  if (view.name === 'setup') return <SetupStep seed={view.seed} uri={view.uri} pending={pending} error={error} onSubmit={confirmCode}
    title={view.first ? 'Set up your authenticator' : 'Set up a new authenticator'}
    intro={view.first ? undefined : 'Your recovery code was accepted and your old authenticator no longer works. Scan this code to set up a new one.'}
    warning={view.first ? 'Your setup access is already used. If you leave before confirming, an operator must reset your access.'
      : 'Your recovery code is already used and your old authenticator is revoked. If you leave before confirming, an operator must reset your access.'} />;
  if (view.name === 'code') return <CodeStep pending={pending} error={error} recovery={recovery} onRecoveryChange={setRecovery} onSubmit={confirmCode}
    title="Enter your code" intro={recovery ? undefined : `Signing in as ${view.email}. Enter the six-digit code from your authenticator app.`}
    onBack={restart} backLabel="Use a different account" />;
  if (view.name === 'enroll') return <form className="hm-shell-login-form" aria-label="Set up your account" onSubmit={enroll}>
    <h3>Set up your account</h3>
    <p className="hm-shell-muted">Your operator gave you a one-use setup access. Choose your own password, then link an authenticator app.</p>
    <Field label="Setup access" description="Paste it exactly as received. It works once and lasts 24 hours.">
      <Input name="access" type="password" autoComplete="off" spellCheck={false} required disabled={pending} />
    </Field>
    <Field label="New password" description="12 to 1024 characters. Only you know it; your operator cannot see or set it.">
      <Input name="password" type="password" autoComplete="new-password" minLength={12} maxLength={1024} required disabled={pending} />
    </Field>
    <Field label="Repeat the password"><Input name="confirm" type="password" autoComplete="new-password" minLength={12} maxLength={1024} required disabled={pending} /></Field>
    {error && <Banner status="danger" title="Setup could not start" announce>{error}</Banner>}
    <Button type="submit" variant="primary" fullWidth disabled={pending}>{pending ? <><Spinner decorative size="sm" /> Checking…</> : 'Continue'}</Button>
    <div className="hm-local-links"><Button type="button" variant="secondary" disabled={pending} onClick={restart}>Back to sign in</Button></div>
  </form>;
  return <form className="hm-shell-login-form" aria-label="Sign in with email" onSubmit={signIn}>
    <Field label="Email"><Input name="email" type="email" autoComplete="username" maxLength={254} required disabled={pending} /></Field>
    <Field label="Password"><Input name="password" type="password" autoComplete="current-password" maxLength={1024} required disabled={pending} /></Field>
    {error && <Banner status="danger" title="Sign-in refused" announce>{error}</Banner>}
    <Button type="submit" variant="primary" fullWidth disabled={pending}>{pending ? <><Spinner decorative size="sm" /> Checking…</> : 'Sign in with email'}</Button>
    <div className="hm-local-links"><Button type="button" variant="secondary" disabled={pending} onClick={() => { setError(''); setView({ name: 'enroll' }); }}>First time here? Set up your account</Button></div>
  </form>;
}
