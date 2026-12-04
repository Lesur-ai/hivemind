import React, { useEffect, useRef, useState } from 'react';
import { Banner, Button, Field, Input, Lozenge } from '@lesur-ai/hivemind-ui';
import { uuid4 } from './requestId.js';

const NATIVE = '/api/auth17/native/';

async function post(route, token, body) {
  const response = await fetch(NATIVE + route, {
    method: 'POST', credentials: 'omit', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: JSON.stringify(body),
  });
  const payload = await response.json().catch(() => null);
  return { ok: response.ok, status: response.status, payload };
}

function lookupFailure({ status, payload }) {
  if (status === 404) return 'No user has this email. The person must sign in once (through the identity provider) or have a local user created for them in Users, then look again.';
  if (status === 409) return `Several users share this email in different trust domains. Enter the trust domain ID of the intended one. Candidates: ${(payload?.trust_domain_ids || []).join(', ')}.`;
  if (status === 400) return 'Enter a valid email address (and a valid trust domain ID when you give one).';
  // A member who pastes their setup access here is sent to their own button, named as LocalLogin labels it.
  if (status === 401 || status === 403) return 'This is not a valid operator bootstrap credential: it may be wrong or expired. If you received a setup access to create your account, go to the sign-in page and use “First time here? Set up your account”.';
  return 'The lookup was not confirmed. Check the operator configuration and try again.';
}

// Find an existing user by email, show the exact identity, then explicitly grant the
// existing deployment_operator capability to that user through the unchanged
// server-issued operation envelope. The lookup grants nothing.
export function FirstOperator({ onGranted }) {
  const [token, setToken] = useState('');
  const [email, setEmail] = useState('');
  const [domain, setDomain] = useState('');
  const [user, setUser] = useState(null);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState(null);
  const grant = useRef(null);
  const form = useRef(null);
  // Selector of the button whose request is running.
  const trigger = useRef(null);
  // A request disables the fields and its button, and a recorded grant removes that button. Once it has settled,
  // a focus lost that way goes back to the button, else to the result (#3329); a focus moved elsewhere stays there.
  useEffect(() => {
    if (pending || !trigger.current) return;
    const target = form.current.querySelector(trigger.current) ?? form.current.querySelector('.hm-operator-outcome');
    trigger.current = null;
    if (document.activeElement === document.body) target?.focus();
  }, [pending]);
  // The grant is bound to the user shown. Editing what identifies that user drops both; the
  // token is not part of the request, so changing it keeps an unconfirmed grant retryable.
  function identify(setter) { return event => { grant.current = null; setUser(null); setNotice(null); setter(event.target.value.trim()); }; }
  async function find(event) {
    event.preventDefault();
    if (pending || !token || !email) return;
    trigger.current = 'button[type="submit"]';
    setPending(true); setNotice(null); setUser(null); grant.current = null;
    try {
      const result = await post('user-lookups', token, domain ? { email, trust_domain_id: domain } : { email });
      if (result.ok && result.payload?.user) setUser(result.payload.user);
      else setNotice({ status: 'warning', message: lookupFailure(result) });
    } catch (_) { setNotice({ status: 'warning', message: lookupFailure({}) }); }
    finally { setPending(false); }
  }
  async function assign() {
    if (pending || !user) return;
    trigger.current = '[data-operator-grant]';
    setPending(true); setNotice(null);
    try {
      if (!grant.current) {
        const action = { target_kind: 'user', target_id: user.user_id, purpose: 'first deployment operator' };
        grant.current = { parent_request_id: uuid4(), action };
      }
      const result = await post('deployment-grants', token, grant.current);
      if (!result.ok) throw new Error();
      setUser({ ...user, deployment_operator: true }); setToken(''); grant.current = null;
      setNotice({ status: 'success', message: 'Operator grant recorded. Sign in with that account.' });
      onGranted?.();
    } catch (_) {
      setNotice({ status: 'warning', message: 'The grant was not confirmed. Retry to reuse the same request, or look the user up again to see its current state.' });
    } finally { setPending(false); }
  }
  return <form ref={form} className="hm-shell-login-form" onSubmit={find} aria-label="Assign the first operator">
    <p className="hm-shell-muted">After the person has signed in once, find their account by email, check that it is the intended one, then grant the operator capability. The lookup grants nothing.</p>
    <Field label="Bootstrap credential" description="Held by the person who deployed this server; members do not have one. It is sent only to this server over HTTPS and is never stored.">
      <Input type="password" autoComplete="off" value={token} disabled={pending} onChange={event => setToken(event.target.value)} />
    </Field>
    <Field label="User email"><Input type="email" autoComplete="off" maxLength={254} value={email} disabled={pending} onChange={identify(setEmail)} /></Field>
    <Field label="Trust domain ID" description="Only needed when several users share this email.">
      <Input type="text" autoComplete="off" spellCheck={false} value={domain} disabled={pending} onChange={identify(setDomain)} />
    </Field>
    <Button type="submit" variant="secondary" disabled={pending || !token || !email}>{pending && !user ? 'Looking up…' : 'Find user'}</Button>
    {user && <dl className="hm-shell-muted" aria-label="Matching user">
      <dt>Email</dt><dd>{user.display_email}</dd>
      <dt>User ID</dt><dd><code className="hm-shell-code">{user.user_id}</code></dd>
      <dt>Trust domain</dt><dd><code className="hm-shell-code">{user.trust_domain_id}</code></dd>
      <dt>Status</dt><dd><Lozenge status={user.eligible ? 'success' : 'neutral'}>{user.user_status}</Lozenge></dd>
    </dl>}
    {user && !user.eligible && <Banner status="warning" title="No grant possible" announce>This user is not active, so no grant is possible.</Banner>}
    {user && user.eligible && user.deployment_operator && <Banner status="information" title="Already an operator" announce>This user already holds the operator capability.</Banner>}
    {user && user.eligible && !user.deployment_operator && <Button type="button" variant="primary" data-operator-grant="" disabled={pending || !token} onClick={() => void assign()}>{pending ? 'Granting…' : `Grant operator to ${user.display_email}`}</Button>}
    {notice && <div tabIndex={-1} className="hm-operator-outcome">
      <Banner status={notice.status} title={notice.status === 'success' ? 'Operator granted' : 'Not completed'} announce>{notice.message}</Banner>
    </div>}
  </form>;
}
