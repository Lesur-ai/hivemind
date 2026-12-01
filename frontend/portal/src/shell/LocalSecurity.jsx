import React, { useEffect, useRef, useState } from 'react';
import { Banner, Button, Card, Field, Input, Spinner } from '@lesur-ai/hivemind-ui';
import { CodeStep, RecoveryCodes, SetupStep } from './LocalFactor.jsx';
import { PENDING_CSRF, failureMessage, localCall } from './localAuth.js';

const TITLES = {
  password: 'Change password',
  replace: 'Replace authenticator',
  codes: 'Regenerate recovery codes',
};

// Password, authenticator and recovery-code changes for a signed-in person who has local access. Each one
// re-proves the current password, then a fresh factor (#1597); confirming replaces this browser session
// without extending its deadline and ends the person's other local sessions. `blocked`: another exclusive
// operation of the screen (a mutation, a one-time secret, a pending tenant switch) holds the session.
// `onSessionChange`: a confirmed change issued this tab a new session, which the screen must read again.
export function LocalSecurity({ email, onExclusiveChange, onSessionChange, blocked = false }) {
  const [flow, setFlow] = useState(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const busy = useRef(false);
  const held = useRef(blocked);
  held.current = blocked;
  useEffect(() => { onExclusiveChange?.(pending || !!flow); }, [pending, flow, onExclusiveChange]);
  useEffect(() => () => { onExclusiveChange?.(false); }, [onExclusiveChange]);

  async function run(task) {
    if (busy.current || held.current) return;
    busy.current = true; setPending(true); setError('');
    try { await task(); } finally { busy.current = false; setPending(false); }
  }
  const open = operation => { if (held.current) return; setNotice(''); setError(''); setFlow({ operation, step: 'password' }); };
  const close = message => { setFlow(null); setError(''); if (message) setNotice(message); };

  function reprove(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const password = String(data.get('current') ?? '');
    const body = { email, password, operation: flow.operation };
    if (flow.operation === 'password') {
      body.new_password = String(data.get('next') ?? '');
      if (body.new_password !== String(data.get('confirm') ?? '')) { setError('The two new passwords differ. Type the same password twice.'); return; }
    }
    void run(async () => {
      const result = await localCall('start', body);
      form.reset();
      if (result.ok && result.data.stage === 'totp') setFlow({ operation: flow.operation, step: 'code' });
      else setError(failureMessage(result, 'security'));
    });
  }

  function confirm(code) {
    // A recovery code accepted here would revoke the current authenticator and local sessions before any
    // new one is confirmed, and Cancel could not undo it: recovery is done from the sign-in page.
    if (flow.step === 'code' && !/^[0-9]{6}$/.test(code)) {
      setError('Enter the six-digit code from your authenticator. Recovery codes are used on the sign-in page: one ends your current authenticator, so it is not accepted here.');
      return;
    }
    void run(async () => {
      const result = await localCall('finish', { code }, PENDING_CSRF);
      if (!result.ok) { setError(failureMessage(result, 'security')); return; }
      if (result.data.stage === 'enroll') { setFlow({ operation: flow.operation, step: 'setup', seed: result.data.seed, uri: result.data.uri }); return; }
      onSessionChange?.();
      if (result.data.recovery_codes?.length) { setFlow({ operation: flow.operation, step: 'recovery', codes: result.data.recovery_codes }); return; }
      close(flow.operation === 'password' ? 'Password changed. Your other sessions have ended.' : 'Changed.');
    });
  }

  const title = flow && TITLES[flow.operation];
  let body = null;
  if (flow?.step === 'recovery') {
    body = <RecoveryCodes codes={flow.codes} doneLabel="Done"
      onDone={() => close(flow.operation === 'replace' ? 'Authenticator replaced. Your previous recovery codes no longer work.' : 'New recovery codes saved. The previous ones no longer work.')} />;
  } else if (flow?.step === 'setup') {
    body = <SetupStep seed={flow.seed} uri={flow.uri} pending={pending} error={error} onSubmit={confirm} title="Set up the new authenticator"
      intro="Your current authenticator keeps working until this one is confirmed." onBack={() => close('Nothing changed. Your current authenticator still works.')} backLabel="Cancel" />;
  } else if (flow?.step === 'code') {
    body = <CodeStep pending={pending} error={error} recovery={false} onSubmit={confirm} title={title}
      intro="Enter a fresh six-digit code from your current authenticator to confirm." onBack={() => close()} backLabel="Cancel" />;
  } else if (flow) {
    body = <form className="hm-shell-login-form" aria-label={title} onSubmit={reprove}>
      <h3>{title}</h3>
      <Field label="Current password"><Input name="current" type="password" autoComplete="current-password" maxLength={1024} required autoFocus disabled={pending} /></Field>
      {flow.operation === 'password' && <>
        <Field label="New password" description="12 to 1024 characters."><Input name="next" type="password" autoComplete="new-password" minLength={12} maxLength={1024} required disabled={pending} /></Field>
        <Field label="Repeat the new password"><Input name="confirm" type="password" autoComplete="new-password" minLength={12} maxLength={1024} required disabled={pending} /></Field>
      </>}
      {error && <Banner status="danger" title="Not confirmed" announce>{error}</Banner>}
      <Button type="submit" variant="primary" disabled={pending || blocked}>{pending ? <><Spinner decorative size="sm" /> Checking…</> : 'Continue'}</Button>
      <Button type="button" variant="secondary" disabled={pending} onClick={() => close()}>Cancel</Button>
    </form>;
  }
  // A DS section of the Security panel, always open: a step in progress is never folded away.
  return <Card headingLevel={2} title="Password and authenticator" className="hm-account-local"
    description={`The password and authenticator you use to sign in with ${email}. Each change asks for your current password and a fresh code.`}>
    <div className="hm-account-section">
      <p className="hm-shell-muted">If you lose both your authenticator and your recovery codes, a deployment operator must reset your access.</p>
      {notice && <p role="status">{notice}</p>}
      {body || <div className="hm-local-links">{Object.entries(TITLES).map(([operation, label]) =>
        <Button key={operation} type="button" variant="secondary" disabled={blocked} onClick={() => open(operation)}>{label}</Button>)}</div>}
    </div>
  </Card>;
}
