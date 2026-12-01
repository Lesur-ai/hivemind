import React from 'react';
import { Badge, Banner, Button, Drawer, Table, TableHeader, TableBody, TableRow, TableHead, TableCell, ToggleGroup, ToggleGroupItem } from '@lesur-ai/hivemind-ui';
import { ConfigSection } from './ConfigurationView.jsx';

const routes = {mcp:'MCP', api:'Interface / API', mesh:'Mesh'};
const definitions = [
  ['body_bytes','Request body ceiling','bytes'],
  ['transport','Transport timeouts','seconds'],
  ['read_seconds','Transport read timeout','seconds'],
  ['write_seconds','Transport write timeout','seconds'],
  ['headers_seconds','Response header timeout','seconds'],
  ['rate_events','Route request budget','requests'],
  ['global_events','Global request budget','requests'],
  ['rate_key','Route rate limit identity',''],
  ['global_key','Global rate limit identity',''],
  ['body_inspection','Body inspection',''],
  ['tool_body_inspection','/api/tool body inspection',''],
  ['inspection_bytes','Coraza inspection boundary','bytes'],
  ['inspection_no_files_bytes','Coraza non-file inspection boundary','bytes'],
  ['inspection_action','Beyond inspection boundary',''],
  ['inbound_score','Inbound anomaly threshold',''],
  ['outbound_score','Outbound anomaly threshold',''],
];
const format = (value, unit) => {
  if (typeof value === 'boolean') return value ? 'Enabled' : 'Bypassed';
  if (value === 'remote_host') return 'Network peer (proxy)';
  if (value === 'client_ip') return 'Trusted client IP';
  if (value === 'other') return 'Other key · not qualified';
  if (value === 'ProcessPartial') return 'Partial inspection';
  if (value === 'Reject') return 'Reject';
  if (unit === 'bytes' && value >= 1024 && value % 1024 === 0) return `${value / 1024 ** (value >= 1048576 ? 2 : 1)} ${value >= 1048576 ? 'MiB' : 'KiB'}`;
  if (unit === 'seconds' && value >= 60 && value % 60 === 0) return `${value / 60} min`;
  return `${value}${unit ? ' ' + unit : ''}`;
};
export function matchingNetworkRoutes(section, query) {
  const search = query.trim().toLowerCase();
  if (!search) return [];
  return Object.entries(routes).filter(([route,label]) => {
    const values = (section?.hops || []).flatMap(hop => Object.entries(hop.routes?.[route]?.metrics || {})
      .map(([key,value]) => `${key} ${format(value, definitions.find(item => item[0] === key)?.[2] || '')}`));
    return `${label} WAF HTTPS proxy network ${definitions.map(item => item.join(' ')).join(' ')} ${values.join(' ')}`.toLowerCase().includes(search);
  }).map(([route]) => route);
}
export function useUpstreamStale(section) {
  const [clock, setClock] = React.useState(Date.now());
  const expiry = section?.hops?.some(hop => hop.status === 'ok') ? Date.parse(section.observed_at || '') + (section.max_age_seconds || 0) * 1000 : NaN;
  React.useEffect(() => {
    setClock(Date.now());
    if (!Number.isFinite(expiry)) return;
    const timer = setTimeout(() => setClock(Date.now()), Math.max(0, expiry - Date.now() + 1));
    return () => clearTimeout(timer);
  }, [expiry]);
  return section?.status === 'stale' || Number.isFinite(expiry) && clock > expiry;
}
export function ConfigurationNetwork({ section, route, onRoute, stale }) {
  const [detail, setDetail] = React.useState(null);
  const hops = ['proxy','waf'].map(service => section?.hops?.find(hop => hop.service === service));
  const available = hop => hop?.status === 'ok';
  const metrics = hop => hop?.routes?.[route]?.metrics || {};
  const cell = (hop, key, unit) => {
    if (!available(hop)) return <span className="hm-config-muted">Not verified</span>;
    if (hop.routes[route].enabled === false) return <span className="hm-config-muted">Inactive route</span>;
    if (key === 'transport') {
      const values = ['read_seconds','write_seconds','headers_seconds'].map(key => metrics(hop)[key]);
      return <span className="hm-config-network-value">{values.every(v => v !== undefined && v === values[0])
        ? <><span className="hm-config-value">{format(values[0], 'seconds')}</span><small>Read / write / response headers</small></>
        : values.some(v => v !== undefined) ? values.map((v,index) => <span key={index}>{['Read','Write','Headers'][index]}: {v === undefined ? 'Not qualified' : format(v,'seconds')}</span>)
        : <span className="hm-config-muted">Not explicitly configured<br />Defaults not qualified</span>}{stale ? <small>Last observation · stale</small> : null}</span>;
    }
    const value = metrics(hop)[key];
    if (value === undefined) return <span className="hm-config-muted">Not explicitly configured<br />Defaults not qualified</span>;
    const window = metrics(hop)[key === 'global_events' ? 'global_window_seconds' : 'rate_window_seconds'];
    return <><span className="hm-config-value">{key === 'body_inspection' && hop.service === 'proxy' && value === false ? 'Not present at this hop' : format(value, unit)}</span>
      {unit === 'requests' ? <small>per {window ?? 'unverified'} seconds</small> : null}
      {unit === 'bytes' ? <small>{value.toLocaleString('en-US')} bytes</small> : null}
      {key === 'body_inspection' && metrics(hop).tool_body_inspection === false && route === 'api' ? <small>/api/tool body bypassed</small> : null}
      {key === 'body_inspection' && value && metrics(hop).inspection_bytes ? <small>{metrics(hop).inspection_bytes.toLocaleString('en-US')} bytes · {format(metrics(hop).inspection_action,'')}</small> : null}
      {key === 'rate_events' && metrics(hop).rate_key ? <small>{format(metrics(hop).rate_key,'')}</small> : null}
      {key === 'rate_events' && metrics(hop).global_events ? <small>Global: {metrics(hop).global_events} / {metrics(hop).global_window_seconds} s</small> : null}
      {stale ? <small>Last observation · stale</small> : null}</>;
  };
  const selected = definitions.find(([key]) => key === detail);
  return <div className="hm-config-section">
    <div className="hm-config-route"><ToggleGroup value={[route]} onValueChange={values => values.length && onRoute(values[0])} aria-label="Network route">
      {Object.entries(routes).map(([value,label]) => <ToggleGroupItem key={value} value={value}>{label}</ToggleGroupItem>)}
    </ToggleGroup><Badge color={stale ? 'orange' : section?.status === 'ok' ? 'green' : 'gray'}>{stale ? 'Refresh required' : section?.status === 'ok' ? 'Collected observations' : 'Partially verified / unknown'}</Badge></div>
    <Banner status={stale || !section?.hops?.length ? 'warning' : 'information'} title={stale ? 'Last observations are stale' : 'End-to-end limits are not fully qualified'}>
      {stale ? 'These values no longer prove the currently applied deployment configuration.' : 'Explicit hop limits are shown separately. Omitted proxy defaults stay unqualified; no unlimited or end-to-end value is inferred.'}
    </Banner>
    <ConfigSection title={`Limits · ${routes[route]}`} description={`${route === 'mesh' ? '/mesh/v1* · conditional on Mesh activation' : route === 'api' ? '/api/* · /api/tool inspection is listed separately' : '/mcp*'} · Client → HTTPS proxy → Hivemind WAF → Core`}
      footer={<div className="hm-config-observed"><span className="hm-config-muted">{section?.observed_at ? `Collected: ${section.observed_at}` : 'No qualified deployment report is available.'}</span><Button variant="secondary" onClick={() => setDetail('sources')}>Sources and verification</Button></div>}>
      <Table className="hm-config-network" aria-label={`Limits · ${routes[route]}`}>
        <TableHeader><TableRow><TableHead>Parameter</TableHead><TableHead>HTTPS proxy</TableHead><TableHead>Hivemind WAF</TableHead><TableHead><span className="hm-config-hidden">Details</span></TableHead></TableRow></TableHeader>
        <TableBody>{definitions.filter(([key]) => ['body_bytes','transport','rate_events','body_inspection'].includes(key)).map(([key,label,unit]) => <TableRow key={key} data-network-metric={key}>
          <TableCell><span className="hm-config-network-label">{label}</span></TableCell>
          {hops.map((hop,index) => <TableCell key={index}><div className="hm-config-network-value"><span className="hm-config-mobile-label">{index ? 'Hivemind WAF' : 'HTTPS proxy'}</span>{cell(hop,key,unit)}</div></TableCell>)}
          <TableCell><Button variant="ghost" size="sm" aria-label={`Details · ${label}`} onClick={() => setDetail(key)}>Details</Button></TableCell>
        </TableRow>)}</TableBody>
      </Table>
    </ConfigSection>
    {hops.some(hop => metrics(hop).rate_key === 'remote_host' || metrics(hop).global_key === 'remote_host') ? <Banner status="warning" title="Request budgets may be shared behind a proxy">
      The WAF currently counts the network peer, not each user. Route and global budgets both apply.
    </Banner> : null}
    {hops.some(hop => metrics(hop).inspection_action === 'ProcessPartial') ? <Banner title="Inspection capacity is not a hard request ceiling">
      Coraza may inspect only part of a body beyond its inspection boundary. Body exclusions and application limits still apply separately.
    </Banner> : null}
    <Drawer open={!!detail} onOpenChange={open => !open && setDetail(null)} title={detail === 'sources' ? 'Sources and verification' : selected?.[1] || 'Limit details'}>
      {detail === 'sources' ? <div className="hm-config-section">
      <p className="hm-config-muted">{section?.observed_at ? `Collected: ${section.observed_at} · refresh interval required within ${section.max_age_seconds} seconds.` : 'No qualified deployment report is available.'}</p>
      {hops.map((hop,index) => <div key={index} className="hm-config-source"><strong>{index ? 'Hivemind WAF' : 'HTTPS proxy'}</strong>
        {available(hop) ? <><span>{hop.version} · {hop.proof === 'active_api' ? 'Loaded configuration' : 'Verified startup configuration'}{stale ? ' · stale' : ''}</span>
          <code>{hop.config_sha256}</code><small>Container started: {hop.started_at}</small></> : <span>Not verified · no fallback values substituted</span>}
      </div>)}
    </div>
 : selected ? <div className="hm-config-section"><p>{selected[2] === 'seconds' ? 'This is an individual transport timeout, not a guaranteed total operation duration.' : detail.startsWith('inspection') ? 'Inspection boundaries do not establish the maximum accepted document or HTTP request size.' : detail === 'body_bytes' ? 'This ceiling concerns raw HTTP body bytes, not decoded document size. The application may impose a stricter ceiling.' : 'Values are per hop and route. Missing explicit configuration does not mean unlimited.'}</p>
        {hops.map((hop,index) => <div key={index} className="hm-config-source"><strong>{index ? 'Hivemind WAF' : 'HTTPS proxy'}</strong>{cell(hop,...[selected[0],selected[2]])}{definitions.filter(([key]) => key !== 'transport' && Object.hasOwn(metrics(hop),key) && (selected[0] === 'transport' ? key.endsWith('_seconds') && !key.includes('window') : selected[0] === 'body_inspection' ? /inspection|score/.test(key) : selected[0] === 'rate_events' ? /global|rate_key/.test(key) : false)).map(([key,label,unit]) => <div key={key}><small>{label}</small>{cell(hop,key,unit)}</div>)}</div>)}
        <p className="hm-config-muted">{section?.observed_at || 'Observation unavailable'}</p></div> : null}
    </Drawer>
  </div>;
}
