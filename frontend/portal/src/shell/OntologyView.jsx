import React from 'react';
import { RecommendedBadge } from './space-primitives.jsx';
import { Badge, Button, Card, CodeBlock, Collapsible, Field, Input, Table, TableHeader, TableBody, TableRow, TableHead, TableCell } from '@lesur-ai/hivemind-ui';

const action = (name, extra = {}) => ({ 'data-action': `spaces-ontology-${name}`, ...extra });

function Types({ values = [], label }) {
  return <section><h3>{label} <Badge>{values.length}</Badge></h3>
    <Table aria-label={label}><TableHeader><TableRow><TableHead>Name</TableHead><TableHead>Description</TableHead></TableRow></TableHeader>
      <TableBody>{values.map((item, index) => <TableRow key={index}><TableCell>{item.name}</TableCell><TableCell>{item.description || '—'}</TableCell></TableRow>)}</TableBody>
    </Table></section>;
}

export function Marketplace({ title, items, itemName, description, back, details, select, busy, children }) {
  return <>
    <div className="hm-ontology-library-heading"><div><h3 tabIndex={-1} id={itemName === 'model' ? 'csOntologyLibraryTitle' : undefined}>
      {title} <Badge>{items.length} {itemName}{items.length === 1 ? '' : 's'}</Badge></h3>
      <p className="hm-shell-muted">{description}</p></div>
      {back && <Button variant="ghost" {...back}>Back</Button>}</div>
    <div className="hm-ontology-library" aria-label={title}>
      {items.map(item => <Card key={item.name} title={item.title || item.name} headingLevel={4}
        description={item.summary || item.description} className="hm-ontology-model"
        footer={<>
          <Button variant="ghost" size="sm" disabled={busy} aria-label={`View details for ${item.title || item.name}`}
            {...details(item)}>View details</Button>
          <Button variant="secondary" size="sm" disabled={busy} aria-label={`Use ${item.title || item.name}`}
            {...select(item)}>Use this {itemName}</Button></>} />)}
    </div>
    {children}
  </>;
}

// The Create space dialog (#1876) hosts it under its own disclosure heading.
export function OntologyCreation({ view, theme }) {
  const data = view.data;
  return <section key={view.revision} className="hm-ontology" data-hm-theme={theme} aria-label="Ontology setup">
    {!view.catalogOpen ? <p className="hm-shell-muted">Choose how this space understands its long-term memory. You can change the ontology while its corpus is empty.</p> : null}
    {view.preview ? <div id="csOntologyPreview" tabIndex={-1}>
      <div className="hm-ontology-library-heading"><h3>{view.catalog?.find(item => item.name === view.preview.name)?.title || view.preview.name}</h3>
        <Button variant="ghost" {...action('preview-back')}>Back to library</Button></div>
      {view.preview.busy ? <p role="status">Loading model details…</p> : null}
      {view.preview.error ? <p role="alert">{view.preview.error}</p> : null}
      {view.preview.data ? <div className="hm-ontology-selection">
        <p>{view.preview.data.description}</p>
        <p className="hm-shell-muted">Preview only. Your current choice is kept until you use this model.</p>
        <Button variant="primary" {...action('select', { 'data-name': view.preview.name })}>Use this model</Button>
        <Types values={view.preview.data.entity_types} label="Entity types" />
        <Types values={view.preview.data.relation_types} label="Relation types" />
        <Collapsible title="Complete YAML"><div className="hm-ontology-disclosure">
          <CodeBlock code={view.preview.content} label="Complete YAML definition" hideCopy wrap className="hm-ontology-yaml-code" />
        </div></Collapsible>
      </div> : null}
    </div> : view.catalogOpen ? <Marketplace title="Model library" itemName="model" items={view.catalog || []}
      description="Choose a starting point. You can personalize it before creating the space."
      busy={view.busy} back={action('back')} details={item => action('details', { 'data-name': item.name })}
      select={item => action('select', { 'data-name': item.name })}>
      {!view.catalog?.length ? <p role="status">{view.error ? 'No models could be loaded. Automatic setup remains available.' : 'Loading model library…'}</p> : null}
    </Marketplace> : view.selected === 'auto' ? <div className="hm-ontology-modes" aria-label="Ontology choice">
      <Card title="Automatic" description="Let the first documents define the right concepts and relationships."
        action={<RecommendedBadge />} className="hm-ontology-mode"
        footer={<><span className="hm-shell-muted">Calculated once, then reused.</span><Button id="csOntologyAutomatic" variant="primary" aria-pressed="true"
          {...action('select', { 'data-name': 'auto' })}>Selected</Button></>} />
      <Card title="Start from a model" description="Choose an existing domain model and make it private to this space."
        className="hm-ontology-mode" footer={<Button variant="secondary" {...action('browse')}>Browse models</Button>} />
    </div> : null}
    {view.busy ? <p role="status">Loading ontology…</p> : null}
    {view.error ? <p role="alert">{view.error}</p> : null}
    {!view.catalogOpen && !data && view.selected !== 'auto' ? <div className="hm-ontology-recovery">
      <Button variant="secondary" disabled={view.busy} {...action('browse')}>Choose another model</Button>
      <Button variant="ghost" disabled={view.busy} {...action('select', { 'data-name': 'auto' })}>Use automatic</Button>
    </div> : null}
    {data && !view.catalogOpen ? <div className="hm-ontology-selection">
      <div id="csChosenOntology" tabIndex={-1}><Card title={view.catalog?.find(item => item.name === view.selected)?.title || data.name}
        description={view.catalog?.find(item => item.name === view.selected)?.summary || data.description}
        action={<Badge>{view.custom ? 'Private definition' : 'Chosen model'}</Badge>}
        footer={<><span className="hm-shell-muted">{(data.entity_types || []).length} entity types · {(data.relation_types || []).length} relation types</span>
          <Button variant="ghost" {...action('browse')}>Change model</Button>
          <Button variant="ghost" {...action('select', { 'data-name': 'auto' })}>Use automatic</Button></>} /></div>
      {view.custom ? <>
        <Badge>Private to this space</Badge>
        <Field label="Private ontology name"><Input id="csPrivateName" defaultValue={data.name} maxLength={64} /></Field>
        {['entity_types', 'relation_types'].map(key => <section key={key}>
          <h4>{key === 'entity_types' ? 'Entity types' : 'Relation types'}</h4>
          {(data[key] || []).map((item, index) => <div className="hm-ontology-edit-row" key={`${key}-${index}`}>
            <Field label="Name"><Input data-ontology-key={key} data-index={index} data-field="name" defaultValue={item.name} maxLength={64} /></Field>
            <Field label="Description"><Input data-ontology-key={key} data-index={index} data-field="description" defaultValue={item.description || ''} /></Field>
            <Button variant="ghost" {...action('remove', { 'data-key': key, 'data-index': index })}>Remove</Button>
          </div>)}
          <Button variant="secondary" {...action('add', { 'data-key': key })}>Add {key === 'entity_types' ? 'entity type' : 'relation type'}</Button>
        </section>)}
      </> : <>
        <Button variant="secondary" {...action('customize')}>Personalize for this space</Button>
        <Collapsible title="View model"><div className="hm-ontology-disclosure">
          <Types values={data.entity_types} label="Entity types" /><Types values={data.relation_types} label="Relation types" />
        </div></Collapsible>
      </>}
    </div> : null}
  </section>;
}
