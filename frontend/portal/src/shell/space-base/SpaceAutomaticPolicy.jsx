import React, { useEffect, useRef, useState } from 'react';
import { Banner } from '@lesur-ai/hivemind-ui';
import { AutomaticConsolidationPolicy } from '../AutomaticConsolidationPolicy.jsx';
import { canManagePolicy } from './settings-data.js';
import { localCaller } from './local-caller.js';
import { automaticPolicyInput, expectedAutomaticPolicy } from './automatic-policy.js';

export function SpaceAutomaticPolicy({ snapshot, session }) {
  const section = snapshot.sections.metadata;
  const policy = section?.data?.automatic_consolidation;
  const [inherit, setInherit] = useState(true), [threshold, setThreshold] = useState('');
  const [busy, setBusy] = useState(false), [notice, setNotice] = useState('');
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const policyKey = JSON.stringify(policy ? expectedAutomaticPolicy(policy) : null);
  useEffect(() => {
    setInherit(policy?.source !== 'space');
    setThreshold(Number.isSafeInteger(policy?.threshold) ? String(policy.threshold) : '');
  }, [policyKey]);
  const canManage = canManagePolicy(session());
  const ready = section?.status === 'ready';
  const save = async () => {
    if (!ready || busy || !canManage || !policy) return;
    const value = automaticPolicyInput(inherit, threshold);
    if (value === null) { setNotice('Use a non-negative integer. Save 0 to disable automatic consolidation.'); return; }
    setBusy(true); setNotice('');
    try {
      const result = await snapshot.act('settingsSaveAutomaticPolicy', { threshold: value, expected: expectedAutomaticPolicy(policy) });
      if (!alive.current) return;
      if (result?.status === 'ok') {
        setNotice('Policy saved. The producer checks the threshold in the background.');
        await snapshot.refresh();
      } else if (result?.reason === 'automatic_run_active') {
        setNotice('An automatic run is active. Wait for completion before changing the policy; save 0 to stop new effects.');
      } else if (result?.reason === 'policy_conflict') {
        setNotice('The stored policy changed. Refresh and review it before saving again.');
      } else if (result?.code === 'access_denied' || result?.status === 'unauthorized') {
        setNotice('You no longer have manage access to this space. Refresh your access.');
      } else if (result?.status === 'unknown' || ['stale', 'error'].includes(result?.status) && !result?.code || !result) {
        setNotice('Save outcome is unconfirmed. Refresh the policy before trying again. No automatic retry was sent.');
      } else {
        setNotice('The policy could not be saved. Refresh to check its current state.');
      }
    } catch {
      if (alive.current) setNotice('The current policy could not be verified. Refresh before trying again.');
    } finally { if (alive.current) setBusy(false); }
  };
  return <div>
    {notice ? <Banner status="information" title="Automatic consolidation policy" announce>{notice}</Banner> : null}
    {!ready ? <Banner status="warning" title="Current policy unavailable">Refresh before changing automatic consolidation.</Banner> : null}
    <AutomaticConsolidationPolicy view={{ compact: true, space: policy, inherit, threshold, busy: busy || !ready,
      // #2915: a local caller holds no right to name; the banner above already says the policy is unavailable there.
      canManage, lockedNote: localCaller(session()) ? null : undefined,
      // A local deployment has no sign-in and no rights to name: the server consolidates this common space on its own.
      saveNote: localCaller(session()) ? 'Saving a positive threshold or an enabled default lets the server consolidate this space on its own. It uses the configured inference provider and may incur costs. Save 0 to disable it. Existing notes keep their original authors.' : undefined,
      text: value => value === null || value === undefined ? 'Unknown' : String(value),
      onMode: value => setInherit(value === 'inherit'), onThreshold: setThreshold, onSave: () => { void save(); } }} />
  </div>;
}
