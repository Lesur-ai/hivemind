import { AutomaticConsolidationPolicy } from './AutomaticConsolidationPolicy.jsx';
import React from 'react';
import { Badge, Banner, Button, Card, Collapsible, Dialog, DialogClose, EmptyState, Field, Input, Select, Spinner, Textarea, Table, TableHeader, TableBody, TableRow, TableHead, TableCell, Tabs, TabsList, Tab, TabsPanel } from '@lesur-ai/hivemind-ui';
import './configuration.css';
import { ConfigurationNetwork, matchingNetworkRoutes, useUpstreamStale } from './ConfigurationNetwork.jsx';
import { ServiceDiagnostics } from './DashboardView.jsx';

const sections = {overview:'Overview', memory:'Memory', ai:'AI', network:'Network', security:'Security', advanced:'Advanced'};
const category = row => row.group === 'Memory' || row.group === 'LONG' ? 'memory' : row.group === 'Inference' ? 'ai' : row.group === 'Security' ? 'security' : 'advanced';

const known = data => data && ['ok', 'partial'].includes(data.status);
/* Shared Configuration composition: page header, filter region and DS section. */
export function ConfigHeader({ eyebrow, title, description, actions }) {
  return <header className="hm-config-header"><div>{eyebrow && <p className="hm-config-eyebrow">{eyebrow}</p>}<h1>{title}</h1>
    <p className="hm-config-lede">{description}</p></div>{actions ? <div className="hm-config-actions">{actions}</div> : null}</header>;
}
export function ConfigSection({ title, description, action, footer, children, className }) {
  return <Card headingLevel={2} title={title} description={description} action={action} footer={footer} className={className}>
    <div className="hm-config-section">{children}</div></Card>;
}
function Choice({ label, value, options, change, disabled }) {
  return <Field label={label} className="hm-config-field">
    <Select aria-label={label} value={value} options={options} onValueChange={value => value !== null && change(value)} disabled={disabled} /></Field>;
}
function Filters({ view, children }) {
  return <Card><div className="hm-config-filters" role="group" aria-label="Configuration filters">
    <Choice label="Scope" value={view.scope} change={view.onScope} disabled={view.busy}
      options={[{value:'global',label:'Global'}, ...view.spaces.map(space => ({value:'space:' + space.space_id,label:`Space · ${space.name || space.space_id}`}))]} />
    {children}</div></Card>;
}
function Value({ row, text }) {
  return <span className="hm-config-value">{row.secret
    ? row.presence === undefined ? 'Not observed' : row.presence ? 'Configured' : 'Not configured'
    : row.state === 'inactive' ? 'Inactive compatibility field' : row.state === 'not_observed' ? 'Not observed' : text(row.value)}
    {!row.secret && row.value !== null && row.unit ? <span className="hm-config-muted"> {row.unit}</span> : null}</span>;
}
function Entry({ row, view }) {
  const edited = Object.hasOwn(view.edits, row.key), raw = view.edits[row.key];
  return <div className="hm-config-entry" data-config-key={row.key}>
    <div className="hm-config-entry-heading"><span className="hm-config-entry-label">{row.label}</span><Value row={row} text={view.text} /></div>
    <div className="hm-config-tags"><Badge>{row.service}</Badge>{view.query ? <Badge>{sections[category(row)]}</Badge> : null}<Badge>{row.kind}</Badge>
      {!row.editable ? <span className="hm-config-muted">Read only</span> : null}
      {edited ? <Badge color="blue">{raw === null ? 'Removal pending' : 'Draft'}</Badge> : null}</div>
    <Collapsible defaultOpen={edited} title={`Details · ${row.label}`}>
      <div className="hm-config-section"><code>{row.key}</code><p>{row.help}</p>
        <p className="hm-config-muted">Source: {row.source} · Scope: {row.scope} · Default: {row.default_known ? view.text(row.default) : 'Not declared'}</p>
        {row.editable ? <>
          <Field label="Prepare a new value" description={`${view.typeLabel(row)}${row.origin_only ? ' · Enter a complete new URL; the active value shows origin only.' : ''}`}>
            <Input aria-label={`New value for ${row.key} (${row.service})`} value={edited && raw !== null ? raw : ''}
              onChange={event => view.onEdit(row.key, event.target.value)} disabled={view.busy} placeholder="Leave untouched to keep the active setting" />
          </Field>
          <div className="hm-config-actions">
            {edited ? <Button variant="secondary" onClick={() => view.onUndo(row.key)} disabled={view.busy}>Undo change</Button> : null}
            {row.default_known ? <Button variant="secondary" onClick={() => view.onReset(row.key)} disabled={view.busy}>Prepare removal from .env</Button> : null}
          </div>
        </> : null}
      </div>
    </Collapsible>
  </div>;
}
function Services({ view, upstream, upstreamStale, onNetwork }) {
  const hop = service => upstream?.hops?.find(hop => hop.service === service);
  const rows = [...(view.data?.sections || []).filter(section => section.service !== 'upstream').map(section => [section.service === 'long' ? 'Long-term memory' : 'Core',
    <Badge color={section.status === 'ok' ? 'green' : 'orange'}>{section.status} · {section.entries.length} entries</Badge>]),
    ...['proxy','waf'].map(service => [service === 'waf' ? 'Hivemind WAF' : 'HTTPS proxy', hop(service)?.status === 'ok' && upstreamStale ? <Badge color="orange">Stale</Badge>
      : hop(service)?.status === 'ok' ? <Badge color="green">{hop(service).version}</Badge> : <Badge color="gray">Not verified</Badge>])];
  return <ConfigSection title="Instance services" description="Observed services and the request path in front of Core."
    footer={<Button variant="secondary" onClick={onNetwork}>Inspect network limits</Button>}>
    <Table aria-label="Service status"><TableHeader><TableRow><TableHead>Service</TableHead><TableHead>Observation</TableHead></TableRow></TableHeader>
      <TableBody>{rows.map(([label, status]) => <TableRow key={label}><TableCell>{label}</TableCell><TableCell>{status}</TableCell></TableRow>)}</TableBody></Table>
  </ConfigSection>;
}
// #2118: service diagnostics moved here from the retired Operations page; administrators only.
function Diagnostics({ diagnostics }) {
  if (!diagnostics) return null;
  return <ConfigSection title="Service diagnostics" description="Process counters and dependency samples over the last 24 hours. Administrators only.">
    <div data-config-diagnostics="">{diagnostics.error ? <Banner status="warning" title="Service diagnostics unavailable">{diagnostics.error}</Banner>
      : <ServiceDiagnostics service={diagnostics.service} />}</div>
  </ConfigSection>;
}
function Draft({ view }) {
  const count = Object.keys(view.edits).length;
  return <div className="hm-config-draft">
    <ConfigSection title="Global draft" description={`${count} pending changes`}
      footer={<div className="hm-config-actions"><Button onClick={view.onPreview} disabled={view.busy || !count}>Validate .env preview</Button>
        <Button variant="secondary" onClick={view.onDiscard} disabled={view.busy || !count}>Discard draft</Button></div>}>
      {view.preview ? <div className="hm-config-section"><Banner status="warning" title="Preview · not applied">{view.preview.message}</Banner>
        <p>Restart after deployment: {view.preview.services.join(', ') || 'No services'}.</p>
        <Field label="Changed .env assignments"><Textarea aria-label="Changed .env assignments" value={view.preview.env} readOnly minRows={3} /></Field>
        <p>Remove these keys from the deployment .env: {view.preview.removals.join(', ') || 'None'}.</p>
        <div className="hm-config-actions"><Button variant="secondary" onClick={view.onCopy}>Copy .env changes</Button></div></div>
        : <p className="hm-config-muted">Global changes are prepared here as a .env preview. Nothing is applied to the running instance.</p>}
    </ConfigSection>
  </div>;
}
function Global({ view, status }) {
  const [tab, setTab] = React.useState('overview');
  const [route, setRoute] = React.useState('mcp');
  const upstream = view.data?.sections?.find(section => section.service === 'upstream');
  const upstreamStale = useUpstreamStale(upstream);
  const groups = [...new Set(view.entries.filter(row => view.query || category(row) === tab).map(row => row.group))];
  const rows = view.entries.filter(row => (view.query || category(row) === tab) && (!view.group || row.group === view.group)
    && `${row.label} ${row.key} ${row.help}`.toLowerCase().includes(view.query.toLowerCase()));
  const networkMatches = view.query ? matchingNetworkRoutes(upstream, view.query) : [];
  return <>
    <Filters view={view}>
      <Field label="Search settings" className="hm-config-field hm-config-search"><Input aria-label="Search settings" value={view.query} onChange={event => view.onSearch(event.target.value)} placeholder="Name, key or effect" /></Field>
      {groups.length > 1 ? <Choice label="Family" value={view.group} options={[{value:'', label:'All families'}, ...groups.map(value => ({value,label:value}))]} change={view.onGroup} /> : null}
    </Filters>
    {status}
    {!known(view.data) ? <Banner status="danger" title="Configuration unavailable">{view.data?.message || view.data?.reason || 'This session may not have deployment operator authority.'}</Banner> : null}
    {(view.data?.sections || []).filter(section => section.service !== 'upstream' && section.status !== 'ok').map(section => <Banner key={section.service} status="warning" title={`${section.service} · ${section.status}`}>
      {section.message || 'No effective values are substituted for this unavailable section.'}</Banner>)}
    <Tabs value={tab} onValueChange={value => { setTab(value); view.onGroup(''); view.onSearch(''); }}>
      <TabsList aria-label="Configuration sections">{Object.entries(sections).map(([value,label]) => <Tab key={value} value={value}>{label}</Tab>)}</TabsList>
    <TabsPanel value={tab}>
    {view.query ? <p className="hm-config-muted">Search results across all sections</p> : null}
    {!view.query && tab === 'overview' ? <><Services view={view} upstream={upstream} upstreamStale={upstreamStale} onNetwork={() => setTab('network')} /><Diagnostics diagnostics={view.diagnostics} /></> : null}
    {networkMatches.length ? <ConfigSection title="Matching network observations"><div className="hm-config-actions">{networkMatches.map(value => <Button key={value} variant="secondary" onClick={() => {setTab('network');setRoute(value);view.onGroup('');view.onSearch('');}}>Network · {value === 'api' ? 'Interface / API' : value.toUpperCase()}</Button>)}</div></ConfigSection> : null}
    {!view.query && tab === 'network' ? <ConfigurationNetwork section={upstream} route={route} onRoute={setRoute} stale={upstreamStale} /> : null}
    {view.query || !['overview','network'].includes(tab) ? <>
    <p className="hm-config-muted">{rows.length} entries · Secrets show presence only. Active values are process snapshots; their exact .env/environment origin is not asserted.</p>
    <div className="hm-config-catalogue">{groups.filter(group => rows.some(row => row.group === group)).map(group => <ConfigSection key={group} title={group}
      action={<Badge>{rows.filter(row => row.group === group).length}</Badge>}>
      <div className="hm-config-entries">{rows.filter(row => row.group === group).map(row => <Entry key={`${row.service}:${row.key}`} row={row} view={view} />)}</div>
    </ConfigSection>)}</div>
    {!rows.length && known(view.data) ? <Card><EmptyState headingLevel={2} title="No matching settings" description="Try another search or family." /></Card> : null}
    </> : null}
    </TabsPanel></Tabs>
    <Draft view={view} />
  </>;
}
function RequiredSettings({ data }) {
  const alerts = known(data) && Array.isArray(data.missing_settings) ? data.missing_settings : [];
  const [dismissed, setDismissed] = React.useState('');
  const signature = alerts.map(alert => `${alert.service}:${alert.key}`).join(',');
  return <>
    {signature ? <Banner status="warning" title="Required configuration missing"
      actions={<Button variant="secondary" onClick={() => setDismissed('')}>Review required settings</Button>}>
      Review the settings needed by the affected services.
    </Banner> : null}
    <Dialog open={Boolean(signature) && dismissed !== signature} onOpenChange={open => setDismissed(open ? '' : signature)}
      title="Required configuration missing" closeLabel="Dismiss required settings"
      description="Resolve these deployment settings to restore the affected functions."
      footer={<DialogClose>Close</DialogClose>}>
      <dl className="hm-config-section hm-config-requirements">
        {alerts.map(alert => <React.Fragment key={`${alert.service}:${alert.key}`}>
          <dt><code>{alert.key}</code><Badge>{alert.service}</Badge></dt>
          <dd>{alert.impact} {alert.action}</dd>
        </React.Fragment>)}
      </dl>
    </Dialog>
  </>;
}

export function ConfigurationView({ view }) {
  const status = <>
    {view.spaceError ? <Banner status="warning" title="Spaces unavailable">{view.spaceError}</Banner> : null}
    {view.notice ? <Banner title="Configuration status" announce>{view.notice}</Banner> : null}
  </>;
  return <div className="hm-configuration" onPointerDown={event => {
    const control = event.target.closest('[data-slot="input-control"]');
    if (control && event.target === control) { event.preventDefault(); control.querySelector('input')?.focus(); }
  }}>
    <ConfigHeader eyebrow="Operator tools" title="Configuration"
      description="Understand the running instance. Prepare global changes or save supported space overrides."
      actions={<Button variant="secondary" onClick={view.onRefresh} disabled={view.busy} focusableWhenDisabled>Refresh</Button>} />
    <RequiredSettings data={view.scope === 'global' ? view.data : null} />
    {view.busy && !view.data && !view.space ? <><Filters view={view} />{status}
      <Card><div className="hm-config-loading" role="status"><Spinner label="Loading configuration" /> Loading configuration…</div></Card></>
      : view.scope === 'global' ? <Global view={view} status={status} /> : <><Filters view={view} />{status}<AutomaticConsolidationPolicy view={view} /></>}
  </div>;
}
