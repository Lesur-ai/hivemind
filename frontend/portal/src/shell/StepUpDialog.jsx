import React, { useEffect, useRef, useState } from 'react';
import { Banner, Button, Dialog, DialogClose, Field, Input, Spinner } from '@lesur-ai/hivemind-ui';
import { CodeStep } from './LocalFactor.jsx';
import { writeCsrf } from './browserAccess.js';
import {
  STEP_UP_EVENT, confirmedProviderSession, confirmedUntil, confirmWithProvider, finishLocalStepUp, startLocalStepUp, takePending,
} from './stepUp.js';
import { readBrowserSession } from './session.js';

// What the person was doing, in their words; the server names only a route, tool or Mesh path.
const LABELS = {
  space_delete: 'Delete a space', space_create: 'Create a space', accounts: 'Change a local account',
  reductions: 'Remove or revoke access', user_display_name_set: 'Edit a user display name', user_merge: 'Merge two accounts', approvals: 'Approve agent access', memberships: 'Add an agent to a group',
  agents: 'Create an agent', credentials: 'Issue an agent credential', providers: 'Configure an identity provider',
  groups: 'Create a group', projects: 'Create a project', members: 'Add a group member', grants: 'Grant access',
  'deployment-grants': 'Grant deployment operator rights', 'self.credentials': 'Issue a credential',
  'self.rotations': 'Replace a credential', 'self.revocations': 'Revoke a credential',
  'self.agents.delete': 'Delete an agent',
  'self.agents.space-grant': 'Change an agent’s space access',
  backup_restore: 'Restore a backup', backup_delete: 'Delete a backup', archive: 'Import a backup archive',
  bank_compact: 'Compact memory', bank_repair: 'Repair memory',
};
const label = action => LABELS[action]
  || (action.startsWith('mesh:') ? `Mesh: ${action.slice(5).replaceAll('-', ' ')}` : 'This action');

// The shell owns confirmation; the originating screen owns any allowed continuation.
export function StepUpDialog({ identity }) {
  const [prompt, setPrompt] = useState(null);
  const [stage, setStage] = useState('ask');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [until, setUntil] = useState('');
  const attempt = useRef(null);
  const browser = identity?.auth_mode === 'browser' && !!identity.user_id;
  const method = identity?.step_up?.method === 'local' ? 'local' : 'oidc';

  useEffect(() => {
    if (!browser) return undefined;
    const kept = takePending(identity);
    if (kept) {
      if (kept.destination && kept.destination !== location.hash) location.hash = kept.destination;
      if (!kept.resuming) {
        setPrompt({ action: kept.action, agentFailed: kept.agentFailed });
        setStage(kept.confirmed ? 'returned' : 'interrupted');
        setUntil(identity.step_up?.confirmed_until_utc || '');
      }
    }
    function open(event) {
      if (attempt.current) return;
      const { action = '', resumeAgent } = event.detail || {};
      setPrompt({ action, resumeAgent }); setStage('ask'); setError(''); setBusy(false);
    }
    function leave() {
      if (!attempt.current) return;
      attempt.current.abort();
      attempt.current = null;
      setPrompt(null);
    }
    window.addEventListener(STEP_UP_EVENT, open);
    window.addEventListener('hashchange', leave);
    window.addEventListener('pagehide', leave);
    return () => {
      window.removeEventListener(STEP_UP_EVENT, open);
      window.removeEventListener('hashchange', leave);
      window.removeEventListener('pagehide', leave);
      attempt.current?.abort();
      attempt.current = null;
    };
  }, [browser, identity?.user_id, identity?.session_id]);

  if (!browser || !prompt) return null;
  const close = () => {
    attempt.current?.abort();
    attempt.current = null;
    setPrompt(null); setError(''); setBusy(false);
  };
  const action = label(prompt.action);
  const named = LABELS[prompt.action];

  async function provider() {
    if (attempt.current) return;
    const controller = new AbortController();
    attempt.current = controller;
    const origin = location.href;
    setStage('provider'); setError('');
    const failure = await confirmWithProvider(writeCsrf(), controller.signal);
    if (controller.signal.aborted) return;
    const current = failure === null ? await readBrowserSession() : null;
    if (controller.signal.aborted) return;
    attempt.current = null;
    if (location.href !== origin) { close(); return; }
    if (!confirmedProviderSession(identity, current)) {
      setStage('ask');
      setError(failure || 'This session was not confirmed. Try again if you are still signed in.');
      return;
    }
    if (prompt.resumeAgent) {
      close();
      prompt.resumeAgent();
    } else {
      setUntil(current.step_up.confirmed_until_utc);
      setStage('confirmed');
    }
  }
  async function password(event) {
    event.preventDefault();
    const value = new FormData(event.currentTarget).get('password');
    setBusy(true); setError('');
    const result = await startLocalStepUp(identity.email, String(value || ''));
    setBusy(false);
    if (result.ok) setStage('code');
    else setError(result.status === 0 ? 'Hivemind could not be reached. Try again.'
      : 'Not confirmed. Check your current password. After several failed attempts this account is locked for a few minutes.');
  }
  async function code(value) {
    setBusy(true); setError('');
    const result = await finishLocalStepUp(value);
    setBusy(false);
    if (result.ok && result.data.step_up) { setUntil(result.data.step_up.confirmed_until_utc); setStage('confirmed'); }
    else { setStage('ask'); setError('That code was not accepted. Start again with your password and a current code; each code works once.'); }
  }

  const done = stage === 'confirmed' || stage === 'returned';
  const interrupted = stage === 'interrupted';
  const finished = done || interrupted;
  // One message for both confirmed stages: what the person can do now, what to do next, whether anything
  // was submitted for them, and what the confirmation time means.
  const doneMessage = `${named ? `You can now ${named.charAt(0).toLowerCase()}${named.slice(1)}.` : 'You can now continue.'} `
    + 'Close this message and choose the action again: nothing was submitted for you.'
    + (confirmedUntil(until) ? ` Hivemind will not ask again on this session before ${confirmedUntil(until)}.` : '');
  return <Dialog open onOpenChange={value => { if (!value && !busy) close(); }}
    title={prompt.agentFailed ? 'Creation not resumed' : interrupted ? 'Identity not confirmed' : done ? 'Identity confirmed' : 'Confirm it is you'}
    description={finished ? undefined : `${action} needs a recent confirmation of your identity on this session.`}
    footer={<DialogClose disabled={busy}>{finished ? 'Close' : 'Cancel'}</DialogClose>}>
    <div className="hm-step-up" data-step-up-stage={stage}>
      {prompt.agentFailed ? <p role="status">The agent was not created. Open Create agent to try again.</p>
        : interrupted ? <p role="status">Nothing was submitted. Choose the action again to confirm your identity.</p>
        : done ? <p role="status">{doneMessage}</p>
        : <p className="hm-shell-muted">Nothing was changed. Your rights stay the same; this only confirms that you are still the person
          signed in. {prompt.resumeAgent && method === 'oidc' ? 'The Portal will finish creating the agent when you return.' : 'You can then continue where you left off.'}</p>}
      {error && <Banner status="danger" title="Not confirmed" announce>{error}</Banner>}
      {stage === 'ask' && method === 'oidc' && <Button variant="primary" onClick={() => { void provider(); }}>
        Continue with your identity provider</Button>}
      {stage === 'provider' && <p role="status"><Spinner decorative size="sm" /> Complete confirmation in the window that opened.
        If you closed it, cancel here and try again.</p>}
      {stage === 'ask' && method === 'local' && <form className="hm-shell-login-form" aria-label="Confirm with your password" onSubmit={password}>
        <Field label="Current password">
          <Input name="password" type="password" autoComplete="current-password" maxLength={1024} required autoFocus disabled={busy} />
        </Field>
        <Button type="submit" variant="primary" fullWidth disabled={busy}>{busy ? <><Spinner decorative size="sm" /> Checking…</> : 'Continue'}</Button>
      </form>}
      {stage === 'code' && <CodeStep pending={busy} error="" title="Confirm with your authenticator" onSubmit={code}
        intro="Enter the six-digit code from your authenticator app." />}
    </div>
  </Dialog>;
}
