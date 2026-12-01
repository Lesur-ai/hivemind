import React, { useEffect, useRef, useState } from 'react';
import {
  AlertDialog, AlertDialogClose, Banner, Button, CodeBlock, Field, Input, Lozenge, Spinner,
} from '@lesur-ai/hivemind-ui';
import { request } from './browserAccess.js';
import { ConfigSection } from './ConfigurationView.jsx';

const TRUST = 'claude-auto-connect';

export function ClaudeAutoConnect({ tenantId, disabled, refreshKey, onBusyChange }) {
  const [trust, setTrust] = useState(null);
  const [issuer, setIssuer] = useState('');
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [reload, setReload] = useState(0);
  const [confirmation, setConfirmation] = useState(null);
  const shown = useRef(null);
  const active = useRef(null);
  const alive = useRef(true);
  const flight = useRef(false);
  const heading = useRef(null);
  const noticeFocus = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    active.current = controller;
    setTrust(null);
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]);
    void request(TRUST, undefined, signal).then(current => {
        if (controller.signal.aborted) return;
        if (current.tenant_id !== tenantId) {
          setNotice({ error: true, text: 'The selected tenant changed. Select the tenant again to continue.' });
          return;
        }
        setIssuer(current.issuer || '');
        setTrust(current);
      }).catch(error => {
        if (!controller.signal.aborted) setNotice({ error: true, text: error.message });
      });
    return () => controller.abort();
  }, [tenantId, refreshKey, reload]);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; onBusyChange(false); };
  }, [onBusyChange]);
  useEffect(() => {
    if (!noticeFocus.current || busy) return;
    noticeFocus.current = false;
    heading.current?.focus();
  }, [busy, notice]);

  async function save(fields, message) {
    if (flight.current || disabled || !trust) return;
    const controller = active.current;
    flight.current = true;
    setBusy(true);
    onBusyChange(true);
    setNotice(null);
    try {
      await request(TRUST, { tenant_id: tenantId, ...fields },
        AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]));
      if (!controller.signal.aborted) {
        noticeFocus.current = true;
        setNotice({ text: message });
        setReload(value => value + 1);
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      let text = error.message;
      if (error.code === 'control_conflict') {
        text = 'These settings changed. Review the current values before saving again.';
      } else if (!error.refused) {
        text = 'The result could not be confirmed. Check the refreshed settings before trying again.';
      }
      setNotice({ error: true, text });
      if (!error.stepUp) {
        noticeFocus.current = true;
        if (!error.refused || error.code === 'control_conflict') setReload(value => value + 1);
      }
    } finally {
      flight.current = false;
      if (alive.current) { setBusy(false); onBusyChange(false); }
    }
  }

  const locked = disabled || busy;
  function changeTrust(value) {
    void save({ issuer: value, expected_revision: trust.revision },
      value ? 'Claude issuer saved.' : 'Claude Auto-connect disabled for this tenant.');
  }
  function confirm(change) {
    shown.current = change;
    setConfirmation(change);
  }
  function confirmTrust(value) {
    if (!trust.issuer) return changeTrust(value);
    confirm({
      title: value ? 'Replace the Claude issuer?' : 'Disable Claude Auto-connect?',
      action: value ? 'Replace issuer' : 'Disable Auto-connect',
      description: 'Existing Claude Auto-connect credentials for this tenant will lose access.',
      apply: () => changeTrust(value),
    });
  }
  return <ConfigSection title="Claude Auto-connect"
    description="Connect a Claude Team or Enterprise organization to this tenant through a trusted issuer.">
    <div ref={heading} tabIndex={-1} role="group" aria-label="Claude Auto-connect settings" className="hm-identity-stack hm-claude-settings">
      {notice?.error ? <Banner status="danger" title="Claude Auto-connect settings" announce>{notice.text}</Banner>
        : notice && <p role="status">{notice.text}</p>}
      {!trust && !notice?.error && <p role="status"><Spinner decorative size="sm" /> Loading settings…</p>}
      {!trust && notice?.error && <div><Button onClick={() => { setNotice(null); setReload(value => value + 1); }}>
        Refresh settings</Button></div>}
      {trust && <>
        <div><Lozenge status={trust.issuer ? 'success' : 'neutral'}>{trust.issuer ? 'Enabled' : 'Disabled'}</Lozenge></div>
        <CodeBlock code={tenantId} label="Tenant ID" title="Tenant ID" copyLabel="Copy tenant ID" />
        <form className="hm-identity-stack" onSubmit={event => {
          event.preventDefault();
          if (issuer.trim() && issuer.trim() !== trust.issuer) confirmTrust(issuer.trim());
        }}>
          <Field label="Claude issuer URL">
            <Input value={issuer} onChange={event => setIssuer(event.target.value)} maxLength={167}
              autoComplete="off" spellCheck={false} disabled={locked} />
          </Field>
          <div className="hm-identity-actions">
            <Button type="submit" disabled={locked || !issuer.trim() || issuer.trim() === trust.issuer}>Save issuer</Button>
            {trust.issuer && <Button type="button" disabled={locked} onClick={() => confirmTrust(null)}>Disable Auto-connect…</Button>}
          </div>
        </form>
        <p className="hm-shell-muted">Members with a matching, verified sign-in email get a dedicated
          claude-auto-connect agent on their first successful connection. It inherits their current read and write
          access within this tenant.</p>
      </>}
    </div>
    <AlertDialog open={!!confirmation} title={shown.current?.title || 'Confirm change'}
      description={shown.current?.description || ''} onOpenChange={open => { if (!open) setConfirmation(null); }}
      footer={<><AlertDialogClose>Cancel</AlertDialogClose>
        <AlertDialogClose variant="danger" disabled={locked || !confirmation} onClick={() => confirmation?.apply()}>
          {shown.current?.action || 'Confirm'}</AlertDialogClose></>} />
  </ConfigSection>;
}
