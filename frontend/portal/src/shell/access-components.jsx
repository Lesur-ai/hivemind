import React, { useEffect, useId, useRef, useState } from 'react';
import {
  Banner, Button, Checkbox, Dialog, DialogClose, DropdownMenu, DropdownMenuItem, EmptyState, Field, Input, Select, Spinner,
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@lesur-ai/hivemind-ui';

// Shared by Identity & Groups, Tenants and Space › Access (#2124): moved unchanged from IdentityAccess.jsx.
const keyOf = row => row.agent_id || row.user_id || row.group_id || row.project_id || row.service_account_id;

// One table composition for every tab: the key columns stay in the row; technical IDs and secondary
// rights open in a detail drawer (row activation); row actions sit in one labelled menu.
// `onOpen` makes a row open its own management drawer instead (a group #2190, a user #2228); it names that action in `openLabel`.
export function Records({ title, columns, rows, empty, label, details, menu, onDetails, onOpen, openLabel = 'open details', density, selected }) {
  if (!rows.length) return <EmptyState headingLevel={3} title={empty} description="Nothing in your current scope." />;
  const actionable = !!menu;
  return <div className="hm-identity-table">
    <Table aria-label={title} density={density}><TableHeader><TableRow>
      {columns.map(([name]) => <TableHead key={name}>{name}</TableHead>)}{actionable && <TableHead>Actions</TableHead>}
    </TableRow></TableHeader><TableBody>
      {rows.map((row, index) => {
        const name = label ? label(row) : String(index + 1);
        const items = actionable ? menu(row) : null;
        // Specific record IDs first: a membership or binding row also carries its group or project ID. Space › Access
        // rows (#2124) carry only `kind` and `id`.
        return <TableRow key={row.membership_id || row.grant_id || row.binding_id || row.credential_id || row.oidc_connection_id || keyOf(row) || row.id || index}
          selected={selected?.(row)}
          {...(onOpen ? { 'aria-label': `${name}, ${openLabel}`, onActivate: () => onOpen(row) }
            : details ? { 'aria-label': `${name}, open details`, onActivate: () => onDetails({ title: name, items: details(row) }) } : {})}>
          {columns.map(([column, render]) => <TableCell key={column}>{render(row)}</TableCell>)}
          {actionable && <TableCell>{Array.isArray(items) && items.length
            ? <DropdownMenu align="end" trigger={<Button size="sm" aria-label={`Actions for ${name}`}>Actions</Button>}>
              {items.map(item => <DropdownMenuItem key={item.label} variant={item.danger ? 'danger' : 'default'} disabled={item.disabled} onClick={item.onClick}>{item.label}</DropdownMenuItem>)}
            </DropdownMenu>
            : typeof items === 'string' ? <span className="hm-identity-muted">{items}</span> : '—'}</TableCell>}
        </TableRow>;
      })}
    </TableBody></Table>
  </div>;
}

// #2759: the server's name rule (`normalize_display_name`): a name read beside people's names cannot pass for an
// e-mail address (`@`, also in its fullwidth forms) or carry invisible characters. Said on the field before sending.
const HIDDEN_CHARACTER = /[\p{C}\p{Z}]/u;
export const NAME_RULE = 'Names can’t contain @ or invisible characters.';
export function nameProblem(value) {
  const name = String(value ?? '').trim().normalize('NFC');
  return name && (name.normalize('NFKC').includes('@') || HIDDEN_CHARACTER.test(name.replaceAll(' ', ''))) ? NAME_RULE : '';
}

// A creation or change form in a DS dialog, opened from its section. The dialog stays open on a refusal
// (the person corrects it) and closes once the request settled otherwise, before any one-time secret opens.
// `open`/`onOpenChange` make it controlled (opened from a row menu, no trigger button of its own).
// Cancel is the DS `DialogClose` (#2317): it asks the dialog to close, like Escape, so the pending guard below holds.
// A field's `validate(value)` returns the message shown on it; submit stays disabled while one is shown.
export function ActionDialog({ title, fields, submit, busy, onSubmit, description, primary, size, open: controlled, onOpenChange,
  renderFields, canSubmit = () => true, resetOnClose = false, cancelLabel = 'Cancel', agentFlow = false, formRef }) {
  const formId = useId();
  const [own, setOwn] = useState(false);
  const open = controlled ?? own;
  const [values, setValues] = useState({});
  const setOpen = next => {
    if (controlled === undefined) setOwn(next);
    if (!next && resetOnClose) setValues({});
    onOpenChange?.(next);
  };
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  // A dialog kept mounted and driven by `open` (so it fades) starts each opening clean: no earlier refusal, no typed leftovers.
  useEffect(() => { if (open) { setError(''); if (resetOnClose) setValues({}); } }, [open]);
  const defaults = Object.fromEntries(fields.map(field => [field.name, field.default || '']));
  const current = { ...defaults, ...values };
  const lock = busy || pending;
  const shown = fields.filter(field => !field.show || field.show(current));
  const problems = Object.fromEntries(shown.filter(field => field.validate).map(field => [field.name, field.validate(current[field.name])]));
  const ready = canSubmit(current) && !Object.values(problems).some(Boolean);
  async function send(event) {
    event.preventDefault();
    if (lock || !ready) return;
    setPending(true); setError('');
    try {
      await onSubmit(current, outcome => {
        if (outcome.refused) setError(outcome.message);
        else { setOpen(false); setValues({}); }
      });
    } catch (_) {
      // Nothing was sent or its outcome is unknown: say so in the form instead of failing silently.
      setError('The request could not be sent. Check the current state before trying again.');
    } finally { setPending(false); }
  }
  return <>
    {controlled === undefined && <Button variant={primary ? 'primary' : 'secondary'} disabled={busy} onClick={() => { setError(''); setOpen(true); }}>{title}</Button>}
    <Dialog open={open} onOpenChange={next => { if (!next && !pending) setOpen(false); }} title={title} description={description} size={size}
      footer={<><DialogClose disabled={pending}>{cancelLabel}</DialogClose>
        <Button type="submit" form={formId} variant="primary" disabled={lock || !ready}>{pending ? <><Spinner decorative size="sm" /> Sending…</> : submit || title}</Button></>}>
      <form ref={formRef} id={formId} className="hm-identity-dialog-form" data-agent-flow={agentFlow || undefined} onSubmit={event => void send(event)}>
        {shown.map(field => field.checkbox ? <Checkbox key={field.name} label={field.label}
          checked={!!current[field.name]} disabled={lock} onCheckedChange={value => setValues(old => ({ ...old, [field.name]: value }))} /> : <Field key={field.name} name={field.name} label={field.label} description={field.description}
          error={problems[field.name] || undefined} required={typeof field.required === 'function' ? field.required(current) : field.required !== false} disabled={lock}>
          {field.options ? <Select options={typeof field.options === 'function' ? field.options(current) : field.options}
            placeholder="Choose…" value={current[field.name] || null} onValueChange={value => setValues(old => ({ ...old,
              ...(['kind', 'association'].includes(field.name) ? { principal: '', member: '', recipient: '', group: '' } : {}),
              ...(field.name === 'resource' ? { role: 'read' } : {}), [field.name]: value || '' }))} />
            : <Input type={field.type || 'text'} maxLength={field.maxLength || 512}
              min={field.min} max={field.max} step={field.step} value={current[field.name]}
              onChange={event => setValues(old => ({ ...old, [field.name]: event.target.value }))} />}
        </Field>)}
        {renderFields?.(current, changes => setValues(old => ({ ...old, ...changes })), lock)}
        {error && <Banner status="danger" title="Not changed" announce>{error}</Banner>}
      </form>
    </Dialog>
  </>;
}

// The DS Dialog and Drawer play their transition only while they stay mounted and `open` changes: mounted already open
// they jump in, unmounted on close they vanish (#2255). A form dialog for one row, or for a new agent, is therefore
// mounted closed in the render where its `target` appears and opened by the next effect, and keeps that target after
// `target` goes null, so its content is still there while it fades out. `instance` is a key: every opening gets fresh form
// state, because a controlled ActionDialog keeps what was typed and any earlier refusal while it stays mounted.
export function useStagedOpen(target) {
  const [stage, setStage] = useState({ present: false, instance: 0, opened: 0 });
  const last = useRef(null);
  if (target) last.current = target;
  if (!!target !== stage.present) setStage({ ...stage, present: !!target, instance: stage.instance + (target ? 1 : 0) });
  useEffect(() => {
    if (stage.present && stage.opened !== stage.instance) setStage(current => ({ ...current, opened: current.instance }));
  }, [stage]);
  return { shown: target ?? last.current, instance: stage.instance, open: stage.present && stage.opened === stage.instance };
}
