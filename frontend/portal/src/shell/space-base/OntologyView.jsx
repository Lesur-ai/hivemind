import React, { useEffect, useId, useState } from 'react';
import { Badge, Banner, Button, Card, Collapsible, Dialog, DialogClose, Drawer, DrawerClose, Lozenge, Spinner, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@lesur-ai/hivemind-ui';
import './ontology-view.css';
import { knownCount } from './contracts.js';
import { documentaryGraph } from './documentary.js';
import { Marketplace } from '../OntologyView.jsx';

// Reuse the current frame/Overview observations; never borrow another corpus or a stale zero.
export function ontologyCorpusCount(snapshot, archive = false) {
  const section = archive ? snapshot.sections.graph : snapshot.sections.overviewAlerts || snapshot.sections.graph;
  const graph = archive ? snapshot.graphArchive === true ? section?.data : null : documentaryGraph(snapshot);
  return ['ready', 'partial'].includes(section?.status) && graph?.status === 'ok'
    && (graph.archive === undefined || graph.archive === archive) && graph.connected === true && graph.reachable === true
    ? knownCount(graph.graph_stats?.document_count) : null;
}

export function SectionState({ section, children }) {
  if (!section || ['idle', 'loading'].includes(section.status) && !section.data) return <p role="status"><Spinner decorative size="sm" /> Loading…</p>;
  if (section.status === 'unauthorized') return <Banner status="warning" title="Access unavailable">Check the current session’s access.</Banner>;
  if (!section.data) return <Banner status="danger" title="Couldn’t load this section">Refresh to try again. Its current value is unknown.</Banner>;
  return <>{section.status === 'stale' ? <Banner status="warning" title="Showing the last available snapshot">Refresh failed; this information may be out of date.</Banner> : null}
    {section.status === 'partial' ? <Banner status="warning" title="Partial response">Some information is unavailable.</Banner> : null}
    {section.status === 'loading' ? <p role="status">Refreshing…</p> : null}{children}</>;
}

// At 600px and below the "Entity types" table keeps a 480px minimum and scrolls inside its own container
// (#2698, delegated decision on PR #2713): that scroller is a tab stop, as the Portal's other scrolling tables are.
const NARROW = '(max-width: 600px)';
function useNarrow() {
  const [narrow, setNarrow] = useState(() => typeof matchMedia === 'function' && matchMedia(NARROW).matches);
  useEffect(() => {
    if (typeof matchMedia !== 'function') return undefined;
    const query = matchMedia(NARROW), update = () => setNarrow(query.matches);
    update(); query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);
  return narrow;
}

function OntologyTypes({ values, label, columns, scrollsNarrow = false }) {
  const narrow = useNarrow();
  if (!Array.isArray(values)) return <p className="hm-space-settings-muted">{label} not supplied in this definition.</p>;
  const cell = value => Array.isArray(value) ? value.map(String).join(', ') : value === undefined || value === null || value === '' ? '—' : String(value);
  // Each table names what it lists (Product Designer, 2026-11-17).
  return <section className="hm-ontology-types"><h3 className="hm-ontology-types-title">{label} <span>{values.length}</span></h3>
    <Table density="compact" aria-label={label} tabIndex={scrollsNarrow && narrow ? 0 : undefined}><TableHeader><TableRow>{columns.map(([, title]) => <TableHead key={title}>{title}</TableHead>)}</TableRow></TableHeader>
    <TableBody>{values.map((item, index) => <TableRow key={index}>{columns.map(([field]) => <TableCell key={field}>{cell(item?.[field])}</TableCell>)}</TableRow>)}</TableBody></Table></section>;
}

function OntologyChoice({ snapshot, section, archive, onClose }) {
  const base = React.useRef(section?.data?.selectionEtag).current;
  const [selected, setSelected] = useState(section?.data?.kind === 'automatic' ? 'auto' : section?.data?.name || '');
  const [models, setModels] = useState(null), [browse, setBrowse] = useState(false);
  const [preview, setPreview] = useState(null), [busy, setBusy] = useState(false), [message, setMessage] = useState('');
  const [submitted, setSubmitted] = useState(false);
  const [picked, setPicked] = useState(false);
  const scope = archive ? 'mid_archive' : 'document';
  const current = section.status === 'ready' && section.data?.canChange === true
    && section.data?.usage === 'empty' && section.data.selectionEtag === base;
  const act = async (name, args) => {
    setBusy(true); setMessage('');
    try { return await snapshot.act(name, args); }
    catch { return { status: 'error', message: 'The request could not be confirmed. Refresh before trying again.' }; }
    finally { setBusy(false); }
  };
  const library = async () => {
    setBrowse(true); setPreview(null);
    const result = await act('ontologyModels');
    if (result?.status === 'ok') setModels(result.models);
    else setMessage(result?.message || 'The model library could not be loaded.');
  };
  const details = async item => {
    const result = await act('ontologyModel', { name: item.name });
    if (result?.status === 'ok' && result.name === item.name && typeof result.content === 'string') {
      const parsed = typeof AdminOntology !== 'undefined' ? AdminOntology.parse(result.content) : null;
      if (parsed?.data) { setPreview({ name: item.name, data: parsed.data }); return; }
    }
    setMessage('This model definition could not be displayed.');
  };
  const save = async () => {
    setSubmitted(true);
    const result = await act('chooseOntology', { scope, ontology: selected, expectedSelection: base });
    if (result?.status === 'ok') { onClose(); void snapshot.refresh().catch(() => {}); }
    else setMessage(result?.message || 'The change could not be confirmed. Refresh before trying again.');
  };
  return <Dialog size="lg" open onOpenChange={value => { if (!value && !busy) onClose(); }}
    title={`Choose ${archive ? 'Memory Vault' : 'document'} ontology`}
    description={`This choice applies only to ${archive ? 'Memory Bank captures' : 'documents added to this space'}. You can change it while this corpus is empty.`}
    footer={<><Button variant="primary" disabled={busy || submitted || browse || !current || !selected || !picked} onClick={() => { void save(); }}>Save ontology choice</Button>
      <Button variant="secondary" disabled={busy} onClick={onClose}>Cancel</Button></>}>
    <div className="hm-ontology-definition">
      {!current ? <Banner status="warning" title="Refresh required">This corpus or its ontology changed. Close this dialog and refresh before choosing again.</Banner> : null}
      {browse ? preview ? <>
        <div className="hm-ontology-library-heading"><h3>{preview.name}</h3><Button variant="ghost" onClick={() => setPreview(null)}>Back to library</Button></div>
        <p>{preview.data.description}</p>
        <OntologyTypes values={preview.data.entity_types} label="Model entity types" columns={[[ 'name', 'Name'], ['description', 'Description']]} />
        <OntologyTypes values={preview.data.relation_types} label="Model relation types" columns={[[ 'name', 'Name'], ['description', 'Description']]} />
        <Button variant="secondary" onClick={() => { setSelected(preview.name); setPicked(true); setBrowse(false); }}>Use this model</Button>
      </> : <Marketplace title="Model library" itemName="model" items={models || []}
        description="Choose the concepts and relationships for this corpus." busy={busy}
        back={{ onClick: () => setBrowse(false) }} details={item => ({ onClick: () => { void details(item); } })}
        select={item => ({ onClick: () => { setSelected(item.name); setPicked(true); setBrowse(false); } })} />
      : <div className="hm-ontology-modes">
        <Card title="Automatic" description={`Build the ontology from the complete first ${archive ? 'memory capture' : 'document corpus'}.`}
          action={selected === 'auto' ? <Badge color="purple">Selected</Badge> : null} className="hm-ontology-mode"
          footer={<Button variant={selected === 'auto' ? 'primary' : 'secondary'} aria-pressed={selected === 'auto'} disabled={busy} onClick={() => { setSelected('auto'); setPicked(true); }}>Use automatic</Button>} />
        <Card title={selected && selected !== 'auto' ? `Model — ${selected}` : 'Start from a model'}
          description="Use a definition from the existing model library."
          action={selected && selected !== 'auto' ? <Badge>Selected</Badge> : null} className="hm-ontology-mode"
          footer={<Button variant="secondary" disabled={busy} onClick={() => { void library(); }}>Browse models</Button>} />
      </div>}
      {busy ? <p role="status"><Spinner decorative size="sm" /> Working…</p> : null}
      {message ? <Banner status="warning" title="Ontology choice">{message}</Banner> : null}
    </div>
  </Dialog>;
}

/**
 * One definition reader and empty-corpus selector, always bound to one scope. `compact` (#1946)
 * is the Documents destination's one-line summary above the catalogue: name, mode, state, the
 * same definition (a drawer there, #1982) and the same empty-corpus choice; the Memory Vault keeps
 * the full card.
 */
export function OntologyView({ snapshot, section, archive = false, indexed = null, compact = false, drawer = false }) {
  const [open, setOpen] = useState(false), [copied, setCopied] = useState('');
  const [choosing, setChoosing] = useState(false);
  const headingId = useId();
  const data = section?.data;
  const readable = !!data?.content && section?.status !== 'unauthorized';
  useEffect(() => { if (!readable) setOpen(false); }, [readable]);
  useEffect(() => { if (section?.status === 'unauthorized' || !data) setChoosing(false); }, [section?.status, data]);
  const parsed = data?.content && typeof AdminOntology !== 'undefined' ? AdminOntology.parse(data.content) : null;
  const schema = parsed?.data;
  const count = name => Array.isArray(schema?.[name]) ? schema[name].length : 'unknown';
  const examples = Array.isArray(schema?.entity_types) ? schema.entity_types.slice(0, 4).map(item => item?.name).filter(name => typeof name === 'string') : [];
  const pending = data?.kind === 'automatic' && data.state === 'pending';
  const unused = data?.usage === 'empty';
  const unconfigured = data?.kind === 'unconfigured';
  const canChoose = unused && data?.canChange === true && section?.status === 'ready'
    && !!data?.selectionEtag && snapshot?.actions?.chooseOntology?.enabled === true;
  const title = archive ? 'Memory Vault ontology' : 'Document ontology';
  const automaticMode = pending ? 'Automatic — on first ingestion' : `Automatic — built from ${archive ? 'memory' : 'documents'}`;
  const modelOrigin = { restored: 'Configuration retained from the restored backup.', saved: 'Saved ontology choice.' }[data?.selectionOrigin] || 'Existing model · origin not reported.';
  const mode = data?.kind === 'automatic' ? automaticMode
    : data?.kind === 'named' ? `${unused && data.selectionOrigin === 'restored' ? 'Restored model' : 'Model'} — ${data.name || schema?.name || 'Name not reported'}` : unconfigured ? 'No ontology chosen yet' : 'Ontology mode not reported';
  const state = unused ? 'Not applied · corpus empty' : pending ? `Awaiting first ${archive ? 'capture' : 'corpus'}`
    : data?.state === 'ready' && data.frozen === true ? 'Fixed'
    : data?.state === 'ready' ? data.frozen === false ? 'Ready · not fixed' : 'Ready · fixed state not reported' : 'State not reported';
  const DefinitionOverlay = drawer ? Drawer : Dialog;
  const CloseDefinition = drawer ? DrawerClose : DialogClose;
  const copy = async () => {
    try { await navigator.clipboard.writeText(data.content); setCopied('Definition copied.'); } catch { setCopied('Copy unavailable in this browser.'); }
  };
  const identity = unused ? 'No ontology applied' : data?.name || (pending ? 'Automatic ontology pending' : 'Identifier not reported');
  const modeBadges = <><Badge color={data?.kind === 'automatic' ? 'purple' : 'gray'}>{mode}</Badge><Badge color="gray">{state}</Badge></>;
  const actions = <><Button variant={compact ? 'ghost' : 'secondary'} size="sm" disabled={!data?.content} onClick={() => { setCopied(''); setOpen(true); }}>{compact ? 'View definition' : `View ${archive ? 'Memory Vault' : 'document'} definition`}</Button>
    {canChoose ? <Button variant="secondary" size="sm" onClick={() => setChoosing(true)}>Change ontology</Button> : null}</>;
  const choice = choosing && section?.status !== 'unauthorized' && data ? <OntologyChoice snapshot={snapshot} section={section} archive={archive} onClose={() => setChoosing(false)} /> : null;
  // One coloured badge per ontology type (Product Designer, 2026-11-17), its meaning on hover and focus. An automatic
  // ontology's generated identifier means nothing to a reader and stays in the definition; a model keeps its name.
  // The state shows only when it is not the settled "Fixed".
  const corpus = archive ? 'memory' : 'documents';
  const [color, label, hint] = data?.kind === 'automatic'
    ? ['purple', 'Automatic', pending ? `Will be learned from the first ${archive ? 'capture' : 'documents'}, then fixed` : `Learned from ${corpus}, then fixed`]
    : data?.kind === 'named' ? unused && data.selectionOrigin === 'restored'
      ? ['teal', 'Restored model', 'Kept from the restored backup']
      : ['blue', 'Model', 'A common or custom definition chosen for this space']
    : unconfigured ? ['gray', 'Not chosen', 'Choose Automatic or a model before the first ingestion']
    : ['gray', 'Unknown', 'Ontology mode not reported'];
  const rules = schema?.extraction_rules && typeof schema.extraction_rules === 'object' ? Object.entries(schema.extraction_rules) : [];
  const warnings = (Array.isArray(data?.warnings) ? data.warnings : []).filter(value => typeof value === 'string');
  const definition = <DefinitionOverlay size="lg" open={open && readable} onOpenChange={setOpen} title={title} closeLabel="Close definition"
      description="Read-only definition. Type statistics describe this schema, not the extracted graph."
      footer={<><Button variant="secondary" onClick={() => { void copy(); }}>Copy YAML</Button><CloseDefinition>Close</CloseDefinition></>}>
      <SectionState section={section}><div className="hm-ontology-definition">
        {/* A property header (Product Designer, 2026-11-17): what this ontology is, line by line. An automatic ontology's
            description is a generic engine sentence, replaced by where it was learned from. */}
        <dl className="hm-ontology-properties">
          <div><dt>ID</dt><dd><code className="hm-ontology-id">{data?.name || 'Not reported'}</code></dd></div>
          <div><dt>Type</dt><dd><Badge color={color}>{label}</Badge></dd></div>
          <div><dt>Status</dt><dd>{state}</dd></div>
          <div><dt>Source</dt><dd>{data?.kind === 'automatic'
            ? `${pending ? 'Will be learned' : 'Learned'} automatically from this space's ${archive ? 'memory captures' : 'documents'}`
            : data?.kind === 'named' ? modelOrigin : 'Not reported'}</dd></div>
          {data?.kind !== 'automatic' && schema?.description ? <div><dt>Description</dt><dd>{schema.description}</dd></div> : null}
          <div><dt>Composition</dt><dd>{count('entity_types')} entity types, {count('relation_types')} relation types</dd></div>
          {warnings.length ? <div><dt>Warnings</dt><dd className="hm-ontology-warnings">{warnings.map((warning, index) => <span key={index}>{warning}</span>)}</dd></div> : null}
        </dl>
        {schema ? <>
          <OntologyTypes scrollsNarrow values={schema.entity_types} label="Entity types" columns={[[ 'name', 'Name'], ['priority', 'Priority'], ['description', 'Description'], ['examples', 'Examples']]} />
          <OntologyTypes values={schema.relation_types} label="Relation types" columns={[[ 'name', 'Name'], ['description', 'Description']]} />
          {/* Only a definition that carries rules shows them; the raw YAML stays one click away with "Copy YAML"
              (Product Designer, 2026-11-17). */}
          {rules.length ? <Collapsible title="Extraction rules"><dl className="hm-maintenance-facts" aria-label="Extraction rules">
            {rules.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{Array.isArray(value) ? value.map(String).join(', ') : String(value ?? '')}</dd></div>)}
            {Object.hasOwn(schema, 'context') ? <div><dt>Extraction context: </dt><dd>{String(schema.context ?? '')}</dd></div> : null}
          </dl></Collapsible> : null}
        </> : null}
        {copied ? <p role="status">{copied}</p> : null}
      </div></SectionState>
    </DefinitionOverlay>;
  if (compact) {
    const name = data?.kind === 'named' ? data.name || schema?.name : null;
    return <section className="hm-ontology-line" aria-labelledby={headingId}>
      {/* The tab already names the corpus: the line says "Ontology" (Product Designer, 2026-11-17). */}
      <h2 id={headingId} className="hm-ontology-line-title">Ontology</h2>
      <SectionState section={section}><span className="hm-ontology-line-body">
        <Badge color={color} tooltip={hint}>{label}</Badge>
        {name ? <strong className="hm-ontology-line-name">{name}</strong> : null}
        {state !== 'Fixed' && !unconfigured ? <Lozenge status="neutral">{state}</Lozenge> : null}
        {parsed?.error ? <span className="hm-ontology-line-note">Definition unreadable · types unknown</span> : null}
        <span className="hm-ontology-line-actions">{actions}</span>
      </span>{choice}{definition}</SectionState>
    </section>;
  }
  return <Card headingLevel={2} title={<>{title} <Badge color="teal">LONG</Badge></>}
    description={archive ? 'Preserved Memory Bank captures.' : 'Documents added to this space.'}>
    <SectionState section={section}><div className="hm-ontology-summary">
      <div className="hm-ontology-identity"><strong>{identity}</strong>
        <div className="hm-ontology-badges">{modeBadges}</div></div>
      <p className="hm-ontology-description" title={schema?.description || undefined}>{unconfigured ? 'Choose Automatic or a model before the first ingestion.' : pending
        ? `The ontology will be built from the complete initial ${archive ? 'memory capture' : 'document corpus'}, then fixed.`
        : schema?.description || 'Description not supplied in this definition.'}</p>
      <dl className="hm-ontology-facts" aria-label="Definition statistics">
        <div><dt>Entity types</dt><dd>{count('entity_types')}</dd></div>
        <div><dt>Relation types</dt><dd>{count('relation_types')}</dd></div>
        <div><dt>{archive ? 'Indexed captures' : 'Indexed documents'}</dt><dd>{Number.isSafeInteger(indexed) && indexed >= 0 ? indexed.toLocaleString('en-GB') : 'Unknown'}</dd></div>
      </dl>
      <p className="hm-ontology-examples">{examples.length ? `Examples: ${examples.join(' · ')}` : 'Type examples are not available.'}</p>
      <p className="hm-ontology-origin">{unused && !unconfigured ? 'Configured for the first ingestion. ' : !archive && indexed === 0 ? 'No documents indexed yet. ' : ''}{data?.kind === 'named' ? modelOrigin
        : data?.kind === 'automatic' ? `${pending ? 'Will be generated' : 'Generated'} from ${archive ? 'Memory Bank captures' : 'the document corpus'}${data.frozen === true ? ' and fixed for subsequent extraction' : ''}.`
        : unconfigured ? 'No ontology choice has been saved.' : 'Setup context is not reported.'}</p>
      {parsed?.error ? <p>The definition could not be displayed. Its types are unknown.</p> : null}
      <div className="hm-ontology-badges">{actions}</div>
    </div>
    {choice}{definition}</SectionState>
  </Card>;
}
