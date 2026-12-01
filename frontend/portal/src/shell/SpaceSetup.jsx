import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Badge, Banner, Button, Card, Checkbox, CodeBlock, Field, Input, Radio, RadioGroup, Select, Textarea } from '@lesur-ai/hivemind-ui';
import { Marketplace } from './OntologyView.jsx';
import { request, spaceAccessActions, spaceAccessLevels } from './browserAccess.js';
import { ManageAccessNotice } from './space-primitives.jsx';
export { ManageAccessNotice } from './space-primitives.jsx';

// Public RULES snapshot at ac5db5874fd1cf438a50614d4c039daa2b391620.
// The instance serves the pinned bytes locally, without a GitHub dependency.
const templates = [
  { name: 'Standard', description: 'General project memory with six MID files.', file: 'live-mem.standard' },
  { name: 'Product management', description: 'Product discovery, strategy, decisions and roadmap.', file: 'product.management' },
  { name: 'Presales', description: 'Proposal evidence, personas and open questions.', file: 'presales' },
  { name: 'Book writing', description: 'Research, narrative design and editorial continuity.', file: 'book' },
  { name: 'Medical demonstration', description: 'Synthetic or de-identified demonstrations only. Exclude patient care.', file: 'medical' },
];

export function RulesSetup({ draft, update, limit }) {
  const { rule, rules, ruleMode, rulePreview } = draft;
  const heading = useRef(null);
  const read = useRef(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  useLayoutEffect(() => { heading.current?.focus(); }, [ruleMode, rulePreview]);
  useEffect(() => () => read.current?.abort(), []);
  const choose = item => update({ rule: item.name, rules: item.markdown, ruleMode: 'selected', rulePreview: null });
  const browse = () => update({ ruleMode: 'catalog', rulePreview: null });
  const load = async (item, apply) => {
    read.current?.abort();
    const abort = new AbortController();
    read.current = abort;
    setError(false);
    setLoading(true);
    try {
      const response = await fetch(`/static/public-rules/${item.file}.memory.bank.md`, { signal: abort.signal });
      if (!response.ok) throw new Error('Template unavailable');
      const markdown = await response.text();
      if (!markdown || markdown.length > limit) throw new Error('Invalid template');
      if (!abort.signal.aborted) apply({ ...item, markdown });
    } catch {
      if (!abort.signal.aborted) setError(true);
    } finally {
      if (!abort.signal.aborted) setLoading(false);
    }
  };
  if (rulePreview) return <div className="hm-ontology-selection">
    <div className="hm-ontology-library-heading"><h3 ref={heading} tabIndex={-1}>{rulePreview.name}</h3>
      <Button type="button" variant="ghost" onClick={browse}>Back to library</Button></div>
    <p>{rulePreview.description}</p>
    <div><Button type="button" variant="primary" onClick={() => choose(rulePreview)}>Use this template</Button></div>
    <CodeBlock code={rulePreview.markdown} label="Rules Markdown preview" hideCopy wrap className="hm-ontology-yaml-code" />
  </div>;
  // #2134: the instance default and custom rules are first-class choices, shown before the catalogue.
  if (ruleMode === 'catalog') return <div className="hm-ontology-selection" ref={heading} tabIndex={-1}>
    <div className="hm-ontology-modes" role="group" aria-label="Rules without a template">
      <Card title="Instance default" description="Apply the rules this instance uses when a space has none of its own."
        className="hm-ontology-mode" footer={<Button type="button" variant="secondary" disabled={loading}
          onClick={() => choose({ name: 'Instance default', markdown: '' })}>Use instance default</Button>} />
      <Card title="Custom rules" description="Write your own Markdown rules for this space."
        className="hm-ontology-mode" footer={<Button type="button" variant="secondary" disabled={loading}
          onClick={() => choose({ name: 'Custom Markdown', markdown: draft.customRules })}>Write custom rules</Button>} />
    </div>
    <Marketplace title="Rules library" itemName="template" items={templates} description="Public Hivemind rules for organizing SHORT notes into MID files."
      back={{ type: 'button', disabled: loading, onClick: () => update({ ruleMode: 'selected' }) }}
      busy={loading}
      details={item => ({ type: 'button', onClick: () => void load(item, rulePreview => update({ rulePreview })) })}
      select={item => ({ type: 'button', onClick: () => void load(item, choose) })} />
    {error && <Banner status="danger" title="Rules template unavailable" announce>Choose a template to try again.</Banner>}
  </div>;
  return <div className="hm-ontology-selection" ref={heading} tabIndex={-1}>
    <Card title={rule} action={<Badge>Selected</Badge>} footer={<>
      <Button type="button" variant="secondary" onClick={browse}>Browse templates</Button>
      {templates.some(item => item.name === rule) && <Button type="button" variant="ghost"
        onClick={() => update({ rulePreview: { ...templates.find(item => item.name === rule), markdown: rules } })}>View details</Button>}
    </>} />
    {rule === 'Custom Markdown' && <Field label="Rules (Markdown)" description={`${rules.length.toLocaleString()} / ${limit.toLocaleString()} characters. Empty uses the instance default.`}>
      <Textarea value={rules} onChange={event => update({ rules: event.target.value, customRules: event.target.value })} maxLength={limit} minRows={4} />
    </Field>}
  </div>;
}

// #2134: one explanation wherever an agent can receive a Manage space grant. It carries no link
// while the product documentation is unpublished (#1688): the explanation is complete in place.
const option = (value, label) => ({ value, label });
const format = value => Number.isSafeInteger(value) ? value.toLocaleString() : 'unavailable';
export const accessLevelLabel = level => spaceAccessLevels.find(option => option.value === level)?.label;
const rank = level => spaceAccessLevels.findIndex(option => option.value === level);

export function inheritedAccess(recipient, recipients) {
  if (recipient.kind !== 'user' || !Array.isArray(recipient.groups)) return '';
  const groups = recipients.filter(row => row.kind === 'group' && recipient.groups.includes(row.id));
  const level = groups.reduce((highest, group) => Math.max(highest, rank(group.level)), rank(recipient.level));
  if (level <= rank(recipient.level)) return '';
  return `${spaceAccessLevels[level].label} via ${groups.filter(group => rank(group.level) === level).map(group => group.name).join(', ')}`;
}

export function useSpaceSetupOptions(space, enabled) {
  const [state, setState] = useState(null);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    const abort = new AbortController();
    request(`space-setup?${new URLSearchParams({ space })}`, undefined, abort.signal).then(
      options => { if (!abort.signal.aborted) setState({ space, retry, options }); },
      () => { if (!abort.signal.aborted) setState({ space, retry, error: true }); },
    );
    return () => abort.abort();
  }, [enabled, space, retry]);
  return { ...(state?.space === space && state.retry === retry ? state : {}), retry: () => setRetry(retry + 1) };
}

export function MemorySetup({ step, draft, update, state }) {
  const { options, error, retry } = state;
  if (!options) return error
    ? <Banner status="danger" title="Space settings unavailable" announce>
      <Button type="button" onClick={retry}>Retry settings read</Button>
    </Banner>
    : <p role="status">Loading instance settings…</p>;
  if (step === 2) return <div className="hm-spaces-create-fields">
    <Field label="Automatic consolidation" description="Eligible SHORT notes trigger consolidation into MID. Automatic runs may use inference capacity.">
      <Select value={draft.shortMode} onValueChange={shortMode => update({ shortMode })} options={[
        option('default', `Instance default · ${format(options.short_threshold)} notes`),
        option('custom', 'At a custom note count'), option('off', 'Off · manual consolidation only'),
      ]} />
    </Field>
    {draft.shortMode === 'custom' && <Field label="Eligible notes" required>
      <Input type="number" min={1} step={1} value={draft.short} onChange={event => update({ short: event.target.value })} />
    </Field>}
  </div>;
  const eligible = options.mid_archive_eligibility === 'eligible';
  return <div className="hm-spaces-create-fields">
    <Field label="Compaction target per file" description="MID files larger than this target can be compacted.">
      <Select value={draft.midMode} onValueChange={midMode => update({ midMode })} options={[
        option('default', `Instance default · ${format(options.mid_file_threshold_bytes)} bytes`), option('custom', 'Custom size'),
      ]} />
    </Field>
    {draft.midMode === 'custom' && <Field label="Target size in UTF-8 bytes" required>
      <Input type="number" min={1} step={1} value={draft.mid} onChange={event => update({ mid: event.target.value })} />
    </Field>}
    <Field label="Automatic ingestion into LONG" description="LONG indexes verified captures retained by MID compaction.">
      <Select value={draft.archive} onValueChange={archive => update({ archive })} options={[
        option('default', `Instance default · ${eligible ? 'On' : 'Off'}`), option('on', 'On'), option('off', 'Off'),
      ]} />
    </Field>
    {!eligible && draft.archive !== 'off' && <Banner status="information" title="Automatic ingestion is paused for this space">
      {options.mid_archive_eligibility === 'not_allowlisted' ? 'This space is outside the instance allowlist.' : 'The instance has paused automatic ingestion.'}
    </Banner>}
  </div>;
}

export function AgentSetup({ draft, update, agents = [] }) {
  const { agentMode, agentIds, agentLevel } = draft;
  return <div className="hm-spaces-create-fields">
    <RadioGroup label="Agent access" value={agentMode} onValueChange={agentMode => update({ agentMode })}>
      <Radio value="none" label="No agents" />
      <Radio value="all" label={`All eligible agents · ${agents.length}`} disabled={!agents.length} />
      <Radio value="selected" label="Selected agents" disabled={!agents.length} />
    </RadioGroup>
    {agentMode === 'selected' && agents.map(agent => <Checkbox key={agent.id} label={agent.name}
      checked={agentIds.includes(agent.id)} onCheckedChange={checked => update({ agentIds: checked
        ? [...agentIds, agent.id] : agentIds.filter(id => id !== agent.id) })} />)}
    {agentMode !== 'none' && <Field label="Agent access level"><Select options={spaceAccessLevels}
      value={agentLevel} onValueChange={agentLevel => update({ agentLevel })} /></Field>}
    {agentMode !== 'none' && agentLevel === 'manage' && <ManageAccessNotice />}
  </div>;
}

export function AccessSetup({ recipients, onChange }) {
  const [query, setQuery] = useState('');
  const [result, setResult] = useState(null);
  const search = useRef(null);
  const term = query.trim();
  useEffect(() => {
    if (term.length < 2) return;
    const abort = new AbortController();
    const timer = setTimeout(() => {
      request(`space-setup?${new URLSearchParams({ q: term })}`, undefined, abort.signal).then(
        value => { if (!abort.signal.aborted) setResult({ ...value, term }); },
        () => { if (!abort.signal.aborted) setResult({ error: true, term }); },
      );
    }, 200);
    return () => { clearTimeout(timer); abort.abort(); };
  }, [term]);
  const matches = result?.term === term && Array.isArray(result.recipients)
    ? result.recipients.filter(candidate => !recipients.some(row => row.id === candidate.id && row.kind === candidate.kind))
    : [];
  const key = row => `${row.kind}:${row.id}`;
  const change = (row, replacement) => onChange(replacement
    ? recipients.map(item => key(item) === key(row) ? replacement : item)
    : recipients.filter(item => key(item) !== key(row)));
  return <div className="hm-spaces-create-fields">
    <Field label="Find people or groups" description="Search the current tenant using at least two characters. Grants apply to this space and do not create a tenant boundary.">
      <Input ref={search} type="search" maxLength={100} value={query} onChange={event => setQuery(event.target.value)}
        onKeyDown={event => { if (event.key === 'Enter') event.preventDefault(); }} />
    </Field>
    {term.length >= 2 && (result?.term !== term ? <p role="status">Searching…</p> : result.error
      ? <Banner status="warning" title="Recipient search unavailable">Change the search to try again.</Banner>
      : !matches.length && <p role="status">No available recipients match.</p>)}
    {!!matches.length && <ul className="hm-space-setup-grants" aria-label="Search results">
      {matches.map(row => <li key={key(row)}><div><strong>{row.name}</strong> <Badge>{row.kind === 'user' ? 'User' : 'Group'}</Badge></div>
        <Button type="button" size="sm" aria-label={`Add ${row.name}`} onClick={() => {
          onChange([...recipients, { ...row, level: 'read' }]); setQuery(''); setResult(null); search.current?.focus();
        }}>Add</Button></li>)}
    </ul>}
    {term.length >= 2 && result?.term === term && result.has_more && <p>Showing the first 20 matches. Refine your search for more.</p>}
    <h3>Selected recipients <Badge>{recipients.length}</Badge></h3>
    {!recipients.length && <p>No recipients added.</p>}
    <ul className="hm-space-setup-grants hm-space-setup-selected" aria-label="Selected recipients">
      {recipients.map(row => <li key={key(row)}>
        <div><strong>{row.name}</strong> <Badge>{row.kind === 'user' ? 'User' : 'Group'}</Badge>
          {inheritedAccess(row, recipients) && <p className="hm-shell-muted">{inheritedAccess(row, recipients)}</p>}</div>
        <div className="hm-agent-space-row">
          <Select aria-label={`Access for ${row.name}`} options={spaceAccessLevels} value={row.level}
            onValueChange={level => change(row, { ...row, level })} />
          <Button type="button" size="sm" aria-label={`Remove ${row.name}`}
            onClick={() => { change(row); search.current?.focus(); }}>Remove</Button>
        </div>
      </li>)}
    </ul>
    {recipients.some(row => row.kind === 'group') && <p className="hm-shell-muted">Group members inherit the group grant. Direct and group access combine.</p>}
  </div>;
}

export async function writeSpaceSetupGrant(spaceId, incarnation, grant) {
  const result = await request('access/actions', {
    parent_request_id: grant.requestId, route: 'grants',
    request: { recipient_kind: grant.kind, recipient_id: grant.id, space_incarnation: incarnation,
      resource: { resource_kind: 'space', resource_id: spaceId, actions: spaceAccessActions(grant.level) },
      purpose: 'Configure access during space creation' },
  }, AbortSignal.timeout(15000));
  if (result?.status !== 'committed' || result.parent_request_id !== grant.requestId) {
    throw new Error('Grant result could not be confirmed.');
  }
}
