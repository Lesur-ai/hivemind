import React, { useState } from 'react';
import { Banner, Button, Card, Collapsible, Field, Input, Select } from '@lesur-ai/hivemind-ui';

const reasons = {
  last_run_completed: 'The last automatic run completed. Waiting for the next threshold check.',
  native_maintenance_unqualified: 'Native automatic maintenance is unavailable on this deployment. Legacy-v3 credentials have no automatic executor.',
  local_maintenance_unqualified: 'Automatic maintenance is unavailable in authentication-off local mode.',
  space_identity_unverified: 'The space identity could not be verified. Inspect its current state before changing the policy.',
  automatic_state_unavailable: 'Current policy or execution status could not be read. Refresh; if it persists, ask an operator to inspect the deployment.',
  automatic_state_unverified: 'The saved setting or execution outcome is uncertain. Inspect the current policy and Activity before retrying.',
  automation_authority_changed: 'Authorization changed before this job started. Refresh the current space policy.',
  automation_capacity: 'Automatic work is paused: its finite budget or attempt quota cannot fit this run. Manual maintenance keeps priority. Saving the policy does not replenish capacity; ask an operator to inspect it.',
  automatic_run_active: 'Wait for the active automatic run before changing its policy. Save 0 to stop new effects.',
  below_threshold: 'Waiting for more eligible notes.',
  cooldown: 'Waiting for the consolidation cooldown.',
  lane_busy: 'Waiting for the current maintenance job.',
  eligibility_not_checked: 'The producer has not checked the threshold yet.',
  automation_not_authorized: 'Automatic execution has not been authorized for this space.',
  automation_authority_unavailable: 'The current automation authority could not be verified. Refresh access and deployment readiness; a current manager can authorize it again.',
  disabled_by_policy: 'Automatic execution is disabled.',
  note_threshold: 'The note threshold triggered this job.',
  automatic_run_needs_attention: 'Inspect Activity and the existing recovery actions before resuming. Saving this policy does not retry the job.',
  direct_local_route_required: 'Automatic maintenance requires a local space; shared Mesh spaces are unsupported.',
  automatic_state_invalid: 'The saved automation state could not be verified. Inspect the space before further maintenance.',
};

/** The existing Configuration policy panel, shared with the space's Settings. */
export function AutomaticConsolidationPolicy({ view }) {
  const [editing, setEditing] = useState(false);
  const policy = view.space;
  const supported = !!policy && ['instance', 'space'].includes(policy.source);
  const canManage = view.canManage !== false;
  const enabled = supported && policy.threshold > 0 && policy.authorized !== false;
  const paused = policy?.state === 'blocked';
  const active = ['running', 'queued'].includes(policy?.state);
  const stopping = !view.inherit && /^\d+$/.test(view.threshold) && Number(view.threshold) === 0;
  const title = paused ? 'Automatic consolidation needs attention' : active ? `Automatic consolidation ${policy.state}`
    : enabled ? 'Automatic consolidation enabled' : 'Automatic consolidation disabled';
  const detail = reasons[policy?.reason] || (supported ? 'Refresh to check current execution.' : 'Refresh to read a supported space policy.');
  const result = policy?.last_result;
  const finished = result?.finished_at ? (typeof window.fmtTimestamp === 'function'
    ? window.fmtTimestamp(result.finished_at) : { text: String(result.finished_at), title: String(result.finished_at), zone: '' }) : null;
  return <Card title="Automatic consolidation" headingLevel={2}
    description="Start consolidation when the eligible SHORT note count reaches the threshold."
    action={view.compact && canManage ? <Button variant="secondary" size="sm" aria-label={editing ? 'Close policy editor' : 'Edit automatic policy'} disabled={view.busy} onClick={() => setEditing(value => !value)}>{editing ? 'Close' : 'Edit'}</Button> : null}>
    <div className="hm-config-section">
    <Banner status={paused || !supported ? 'warning' : 'information'} title={title}>{detail}</Banner>
    <p>Global default: {view.text(policy?.global_threshold)} · Effective threshold: {view.text(policy?.threshold)} notes · {policy?.source === 'space' ? 'Space override' : supported ? 'Instance default' : 'Policy unavailable'}.</p>
    {view.compact ? <Collapsible title="Execution details"><PolicyDetails policy={policy} view={view} result={result} finished={finished} /></Collapsible>
      : <PolicyDetails policy={policy} view={view} result={result} finished={finished} />}
    {active && (!view.compact || editing) ? <p>Wait for this run before changing the policy. Saving 0 stops its next effects and may leave pending work requiring manual recovery.</p> : null}
    {canManage && (!view.compact || editing) ? <div className="hm-config-section hm-config-policy-form">
      <div className="hm-config-form-row">
      <Field label="Policy"><Select aria-label="Policy" value={view.inherit ? 'inherit' : 'override'}
        onValueChange={value => value !== null && view.onMode(value)} disabled={view.busy || !supported}
        options={[{ value: 'inherit', label: 'Inherit global' }, { value: 'override', label: 'Set override' }]} /></Field>
      <Field label="Eligible notes" description="Non-negative integer. 0 disables; inheritance follows the instance default.">
        <Input aria-label="Eligible notes" inputMode="numeric" value={view.threshold}
          onChange={event => view.onThreshold(event.target.value)} disabled={view.busy || !supported || view.inherit} />
      </Field>
      </div>
      <p>{view.saveNote ?? 'Saving a positive threshold or an enabled default authorizes automatic maintenance to continue after you sign out, while your current space rights allow it. It uses the configured inference provider and may incur costs. Save 0 to disable it. Existing notes keep their original authors.'}</p>
      <div className="hm-config-actions"><Button onClick={view.onSave} disabled={view.busy || !supported || active && !stopping}>{view.busy ? 'Saving…' : 'Save overrides'}</Button></div>
    </div> : !canManage && view.lockedNote !== null ? <p className="hm-config-muted">{view.lockedNote ?? 'Managing this policy requires manage access to this space.'}</p> : null}
    </div>
  </Card>;
}

function PolicyDetails({ policy, view, result, finished }) {
  return <div className="hm-config-section">
    {policy?.capacity?.capacity_model === 'store_effect_budget' ?
      <p>Store automatic budget: {policy.capacity.available_units}/{policy.capacity.budget_units} effect units available · {policy.capacity.required_units} required.
        {policy.capacity.runs_limit === null ? null : <> Attempts for this consent: {policy.capacity.runs_used}/{policy.capacity.runs_limit}.</>}
      </p> :
      policy?.capacity ? <p>Automatic budget: {policy.capacity.available_tickets} tickets available · at least {policy.capacity.required_tickets} required. Attempts this authorization/epoch: {policy.capacity.runs_used}/{policy.capacity.runs_limit}.</p> : null}
    {result?.failure_reason === 'automation_capacity' && policy?.reason !== 'automation_capacity' ? <p>{reasons.automation_capacity}</p> : null}
    {policy?.pending_job ? <p>Pending job: <code>{policy.pending_job}</code>. Its outcome must be checked before automatic work resumes.</p> : null}
    {result ? <p>Last automatic result: {result.status}{Number.isSafeInteger(result.notes_processed) ? ` · ${result.notes_processed} notes processed` : ''}{finished ? <> · <time className="hm-space-time" dateTime={result.finished_at} title={finished.title}>{[finished.text, finished.zone].filter(Boolean).join(' ')}</time></> : null}. Inspect Activity for details.</p> : null}
    {result?.maintenance_status ? <p>Follow-up maintenance: {result.maintenance_status.replaceAll('_', ' ')}{['error', 'partial', 'cancelled', 'not_applicable'].includes(result.maintenance_status) ? '. Inspect Activity and the retained recovery evidence before manual maintenance.' : '.'}</p> : null}
  </div>;
}
