import React, { useMemo, useState } from 'react';
import { Banner, Button, Checkbox, Collapsible, Field, Input, Spinner } from '@lesur-ai/hivemind-ui';
import { cleanCode, groupedKey, qrModules } from './localAuth.js';

async function copy(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch (_) { return false; }
}

// Authenticator code or one-use recovery code. One field accepts both so a password manager, a paste
// or an autofill can fill it; the toggle only changes the explanation.
export function CodeStep({ pending, error, recovery, onRecoveryChange, onSubmit, onBack, backLabel, title, intro }) {
  return <form className="hm-shell-login-form" aria-label={title} onSubmit={event => {
    event.preventDefault();
    const code = cleanCode(new FormData(event.currentTarget).get('code'));
    if (code) onSubmit(code);
  }}>
    <h3>{title}</h3>
    <p className="hm-shell-muted">{intro || (recovery
      ? 'Enter one of your saved recovery codes. It works once, then you will set up a new authenticator.'
      : 'Enter the six-digit code from your authenticator app.')}</p>
    <Field label={recovery ? 'Recovery code' : 'Authenticator code'}>
      <Input name="code" type="text" autoComplete="one-time-code" inputMode="text" autoCapitalize="off" autoCorrect="off"
        spellCheck={false} maxLength={64} required autoFocus disabled={pending} />
    </Field>
    {error && <Banner status="danger" title="Not accepted" announce>{error}</Banner>}
    <Button type="submit" variant="primary" fullWidth disabled={pending}>{pending ? <><Spinner decorative size="sm" /> Checking…</> : 'Continue'}</Button>
    <div className="hm-local-links">
      {onRecoveryChange && <Button type="button" variant="secondary" disabled={pending} onClick={() => onRecoveryChange(!recovery)}>
        {recovery ? 'Use my authenticator instead' : 'Use a recovery code instead'}</Button>}
      {onBack && <Button type="button" variant="secondary" disabled={pending} onClick={onBack}>{backLabel}</Button>}
    </div>
  </form>;
}

// Scan the QR or type the setup key, then confirm one code. Shown for first use, after a recovery code
// and when replacing the authenticator; the seed lives only in this component's props.
export function SetupStep({ seed, uri, pending, error, onSubmit, onBack, backLabel, title, intro, warning }) {
  const drawing = useMemo(() => qrModules(uri), [uri]);
  const [copied, setCopied] = useState(false);
  return <form className="hm-shell-login-form" aria-label={title} onSubmit={event => {
    event.preventDefault();
    const code = cleanCode(new FormData(event.currentTarget).get('code'));
    if (code) onSubmit(code);
  }}>
    <h3>{title}</h3>
    <p className="hm-shell-muted">{intro || 'Scan this code with an authenticator app, then enter the six-digit code it shows.'}</p>
    {warning && <Banner status="warning" title="Do not leave this page">{warning}</Banner>}
    {/* Black on white in both themes, with its quiet zone: scanners need that contrast, so this is not a theme island. */}
    <svg role="img" aria-label="QR code to add this account to your authenticator app" className="hm-local-qr"
      viewBox={`0 0 ${drawing.size} ${drawing.size}`} shapeRendering="crispEdges">
      <rect width={drawing.size} height={drawing.size} fill="#fff" />
      <path d={drawing.path} fill="#000" />
    </svg>
    <Collapsible title="Can’t scan? Enter the setup key instead" className="hm-local-key">
      <p className="hm-shell-muted">Add a time-based (TOTP) account in your authenticator and type this key. It is shown only now.</p>
      <p><code className="hm-shell-code" aria-label="Setup key">{groupedKey(seed)}</code></p>
      <Button type="button" variant="secondary" onClick={async () => setCopied(await copy(seed))}>{copied ? 'Copied' : 'Copy setup key'}</Button>
    </Collapsible>
    <Field label="Code from your authenticator">
      <Input name="code" type="text" autoComplete="one-time-code" inputMode="numeric" autoCapitalize="off" spellCheck={false}
        maxLength={16} required autoFocus disabled={pending} />
    </Field>
    {error && <Banner status="danger" title="Not accepted" announce>{error}</Banner>}
    <Button type="submit" variant="primary" fullWidth disabled={pending}>{pending ? <><Spinner decorative size="sm" /> Checking…</> : 'Confirm authenticator'}</Button>
    {onBack && <div className="hm-local-links"><Button type="button" variant="secondary" disabled={pending} onClick={onBack}>{backLabel}</Button></div>}
  </form>;
}

// One-use recovery codes, shown once. Continuing is gated on an explicit "saved" acknowledgement and the
// codes are dropped from the page as soon as the parent unmounts this step.
export function RecoveryCodes({ codes, onDone, doneLabel = 'Continue' }) {
  const [saved, setSaved] = useState(false);
  const [copied, setCopied] = useState(false);
  return <section className="hm-shell-login-form" aria-label="Recovery codes">
    <h3>Save your recovery codes</h3>
    <Banner status="warning" title="Shown only once">Each code works once, after your password, and starts a new authenticator setup.
      Store them somewhere safe and private. If you lose both your authenticator and these codes, an operator must reset your access.</Banner>
    <ol className="hm-local-codes" aria-label="Recovery codes">{codes.map(code => <li key={code}><code className="hm-shell-code">{code}</code></li>)}</ol>
    <Button type="button" variant="secondary" onClick={async () => setCopied(await copy(codes.join('\n')))}>{copied ? 'Copied' : 'Copy all codes'}</Button>
    <Checkbox label="I have saved these recovery codes" checked={saved} onCheckedChange={setSaved} />
    <Button type="button" variant="primary" fullWidth disabled={!saved} onClick={onDone}>{doneLabel}</Button>
  </section>;
}
