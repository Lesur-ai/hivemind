import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Badge, Banner, Button, Card, Checkbox, Dialog, DialogClose, Field, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, Textarea } from '@lesur-ai/hivemind-ui';
import { readDraft, writeDraft } from '../sessionDrafts.js';
import { SettingsBankTree } from './SettingsBankTree.jsx';
import { SpaceDescription, SpaceDisplayName } from './SettingsFiles.jsx';
import { Maintenance } from './Maintenance.jsx';
import { createGcStore, maintenanceActions } from './maintenance.js';
import { SpaceAutomaticPolicy } from './SpaceAutomaticPolicy.jsx';
import { automaticPolicyActions } from './automatic-policy.js';
import { descriptionActions } from './settings-files.js';
import { SpaceRecovery, RecoveryReceipt } from './SpaceRecovery.jsx';
import { createReceiptStore, recoveryActions, recoveryReaders, permitted } from './recovery.js';
import { canEditRules, canManageSettings, canReadAccess, createRulesStore, createSectionFocus, ontologyActions, settingsReaders } from './settings-data.js';
import { localCaller } from './local-caller.js';
import { diffRuleLines, renderRulesDiff } from './settings-diff.js';
import '../rules.css';
import './settings.css';
import { SectionState as State } from './OntologyView.jsx';
import { CreatedBy, normalizeCreatedBy } from '../space-primitives.jsx';

const createdOn = value => {
  const date = typeof value === 'string' ? new Date(value) : null;
  return date && Number.isFinite(date.getTime()) ? date.toLocaleDateString('en-GB', { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' }) : '—';
};

// #3325: the one place the space page reads who created the space and when (#2810 provenance). Display only, so every
// session sees it, whatever its rights.
function SpaceAbout({ snapshot }) {
  const info = snapshot.sections.metadata?.data;
  if (!info) return null;
  return <Card headingLevel={2} title="About this space">
    <dl className="hm-space-settings-facts">
      {normalizeCreatedBy(info.created_by) ? <div><dt>Created by</dt><dd><CreatedBy value={info.created_by} /></dd></div> : null}
      <div><dt>Created</dt><dd>{createdOn(info.created_at)}</dd></div>
    </dl>
  </Card>;
}

function Rules({ snapshot, store, session }) {
  const editor = useSyncExternalStore(store.subscribe, store.get);
  const [reading, setReading] = useState(false), [copied, setCopied] = useState('');
  const copy = async () => {
    try { await navigator.clipboard.writeText(data.rules); setCopied('Rules copied.'); } catch { setCopied('Copy unavailable in this browser.'); }
  };
  const section = snapshot.sections.settingsRules, data = section?.data;
  const readable = !!data?.rules && section?.status !== 'unauthorized';
  useEffect(() => { if (!readable) setReading(false); }, [readable]);
  const canEdit = canEditRules(session()) && section?.status === 'ready' && typeof data?.rules === 'string';
  const user = session()?.user_id, space = snapshot.identity.spaceId;
  const restored = useRef(false);
  useEffect(() => {
    if (!canEdit || restored.current) return;
    restored.current = true;
    const draft = readDraft(user, space, 'rules');
    if (draft !== null && draft !== data.rules) {
      store.open(data.rules, snapshot.identity);
      store.change({ draft });
    }
  }, [canEdit, user, space, data?.rules, snapshot.identity, store]);
  useEffect(() => {
    if (editor && !editor.saving) writeDraft(user, space, 'rules', editor.draft);
  }, [user, space, editor]);
  const input = useRef(null), edit = useRef(null);
  useEffect(() => { if (editor) input.current?.focus(); }, [!!editor]);
  const diff = editor?.mode !== 'edit' && editor ? diffRuleLines(editor.base, editor.draft) : null;
  const close = () => { writeDraft(user, space, 'rules', null); store.close(); requestAnimationFrame(() => edit.current?.focus()); };
  const save = async () => {
    const result = await snapshot.act('settingsSaveRules');
    if (result.status === 'ok') { close(); void snapshot.refresh().catch(() => {}); }
  };
  return <Card headingLevel={2} title="Consolidation rules" description="Instructions the language model follows when SHORT notes are consolidated into MID."
    action={!editor && canEdit ? <Button ref={edit} variant="secondary" size="sm" onClick={() => store.open(data.rules, snapshot.identity)}>Edit</Button> : null}>
    {editor ? <div className="hm-rules-form" data-inline-rules="">
      <div className="hm-rules-mode-bar"><div className="hm-rules-modes" role="group" aria-label="Rules view">
        {['edit', 'changes', 'preview'].map(mode => <Button key={mode} size="sm" variant={editor.mode === mode ? 'primary' : 'secondary'} aria-pressed={editor.mode === mode}
          disabled={editor.saving} onClick={() => store.change({ mode })}>{mode[0].toUpperCase() + mode.slice(1)}</Button>)}
      </div>{diff ? <span aria-label="Changed lines">+{diff.added} −{diff.removed}</span> : null}</div>
      {editor.notice ? <Banner status="warning" title="Rules review" announce>{editor.notice}</Banner> : null}
      {editor.error ? <Banner status="danger" title="Rules not confirmed" announce>{editor.error}</Banner> : null}
      <div hidden={editor.mode !== 'edit'}><Field label="Consolidation rules">
        <Textarea ref={input} value={editor.draft} minRows={10} maxLength={50001} readOnly={editor.saving} onChange={event => store.change({ draft: event.target.value, saved: false })} />
      </Field><p className="hm-space-settings-muted">{editor.draft.length} / 50000</p></div>
      {editor.mode === 'changes' ? <div className="hm-rules-pane" dangerouslySetInnerHTML={{ __html: renderRulesDiff(diff) }} /> : null}
      {editor.mode === 'preview' ? <article className="hm-space-settings-markdown" dangerouslySetInnerHTML={{ __html: window.renderMarkdown(editor.draft) }} /> : null}
      <div className="sd-rules-backup"><Checkbox checked={editor.backup} disabled={editor.saving} onCheckedChange={backup => store.change({ backup: backup === true })}
        label={<>Create a backup of <strong>{snapshot.identity.spaceId}</strong> before saving</>}
        description="Restorable from Backups, which restores the whole space; this is not a rules-only undo." /></div>
      <Banner status="warning" title="Replaces all rules">The next consolidation uses them for every agent in this space. If someone else saves at the same time, the last save wins.</Banner>
      {editor.backupId ? <p className="hm-space-settings-muted" data-rules-backup-id="">Backup: {editor.backupId}</p> : null}
      <div className="hm-space-settings-actions"><Button variant="ghost" size="sm" disabled={editor.saving} onClick={close}>Cancel</Button>
        <Button variant="primary" size="sm" disabled={editor.saving || !canEditRules(session())} onClick={() => { void save(); }}>
          {editor.saving ? 'Working…' : editor.mode === 'edit' ? 'Review changes' : editor.backup ? 'Back up & save rules' : 'Save rules without backup'}</Button></div>
    </div> : <State section={section}>{typeof data?.rules === 'string' && data.rules ? <div className="hm-space-settings-stack">
        <article className="hm-space-settings-markdown hm-rules-excerpt" dangerouslySetInnerHTML={{ __html: window.renderMarkdown(data.rules.slice(0, 500)) }} />
        <div><Button variant="secondary" size="sm" onClick={() => { setCopied(''); setReading(true); }}>Read all rules</Button></div>
      </div>
      : <p className="hm-space-settings-muted">No rules.</p>}</State>}
    <Dialog size="lg" open={reading && readable} onOpenChange={setReading} title="Consolidation rules"
      description="Complete instructions used to consolidate SHORT notes into MID."
      footer={<><Button variant="secondary" onClick={() => { void copy(); }}>Copy rules</Button><DialogClose>Close</DialogClose></>}>
      <State section={section}>{copied ? <p role="status">{copied}</p> : null}
      <article className="hm-space-settings-markdown" dangerouslySetInnerHTML={{ __html: window.renderMarkdown(data?.rules || '') }} /></State>
    </Dialog>
  </Card>;
}

function Access({ section, session }) {
  const data = section?.data;
  const identity = session();
  const can = canReadAccess(identity);
  // A signed-in session has no token metadata to show: who may use a space is managed natively (#1618),
  // in Memory Operations for an operator (#2195) and in Account for everyone else.
  if (identity?.auth_mode === 'browser') {
    const operator = identity.operator_scope === 'deployment_operator';
    return <Card headingLevel={2} title="Access" description="People and agents that can use this space.">
      <p className="hm-space-settings-muted">Access is managed in {operator ? 'Memory Operations' : 'your Account'}, under your current rights.</p>
      <Button variant="secondary" onClick={() => { window.location.hash = operator ? '#/operator/memory' : '#/account/projects'; }}>{operator ? 'Open Memory Operations' : 'Open Account'}</Button>
    </Card>;
  }
  // #1874: the token console is retired. Its read summary stays; administration is not offered or remapped.
  return <Card headingLevel={2} title="Access" description="Tokens that can use this space.">
    {!can ? <p className="hm-space-settings-muted">Token metadata requires an admin session.</p> : <State section={section}>{data?.rows?.length ? <Table density="compact" aria-label="Space access"><TableHeader><TableRow>
      <TableHead>Client</TableHead><TableHead>Can</TableHead><TableHead>Expires</TableHead></TableRow></TableHeader><TableBody>{data.rows.map((row, index) => <TableRow key={index}>
        <TableCell>{row.name}</TableCell><TableCell><span className="hm-space-settings-perms">{row.permissions.map(p => <Badge key={p} color={p === 'admin' ? 'purple' : 'gray'}>{p}</Badge>)}{row.allSpaces ? <span className="hm-space-settings-muted">all spaces</span> : null}</span></TableCell>
        <TableCell>{row.expiresAt ? window.fmtTimestamp(row.expiresAt).text : 'Never'}</TableCell></TableRow>)}</TableBody></Table> : <p className="hm-space-settings-muted">No active token grants access to this space.</p>}</State>}
    {can ? <p className="hm-space-settings-muted">Token administration, revocation and purge are no longer available in the Portal. A signed-in operator manages who may use this space in Users & Groups.</p> : null}
  </Card>;
}

const SECTION_LABELS = { access: 'Access', backups: 'Backups', maintenance: 'Maintenance' };

// Focus the section a historical route asked for, once, on this space only.
function useSectionFocus(focus, spaceId, root) {
  const request = useSyncExternalStore(focus?.subscribe || (() => () => {}), focus?.get || (() => null));
  const [missing, setMissing] = useState(null);
  useEffect(() => {
    if (!request || request.spaceId !== spaceId) return;
    const node = root.current?.querySelector(`[data-settings-section="${request.section}"]`);
    setMissing(node ? null : request.section);
    if (node) {
      node.scrollIntoView?.({ block: 'start' });
      node.focus({ preventScroll: true });
    }
    focus.done(request);
  }, [request, spaceId, focus, root]);
  return missing;
}

export function Settings({ snapshot, store, session, recovery, treeContext, gc, focus }) {
  const root = useRef(null);
  const missing = useSectionFocus(focus, snapshot.identity.spaceId, root);
  return <div ref={root} className="hm-space-settings" data-space-settings="">
    {missing ? <div className="hm-space-settings-notice"><Banner status="warning" title={`${SECTION_LABELS[missing]} unavailable`} announce>
      {localCaller(session()) ? 'This section isn’t available on this local deployment.' // #2915: no session or rights to name
        : missing === 'maintenance' ? 'Maintenance needs manage rights on this space. Your current session can’t run it.' : 'This section isn’t available to your current session.'}</Banner></div> : null}
    <div className="hm-space-settings-wide"><SpaceDisplayName snapshot={snapshot} session={session} /></div>
    <div className="hm-space-settings-wide"><SpaceDescription snapshot={snapshot} session={session} /></div>
    <div className="hm-space-settings-wide"><SpaceAbout snapshot={snapshot} /></div>
    <Rules snapshot={snapshot} store={store} session={session} />
    <SettingsBankTree section={snapshot.sections.settingsBank} focusTree={treeContext?.focusBankTree} onFocused={treeContext?.onTreeFocused} onRetry={() => { void snapshot.refresh().catch(() => {}); }} />
    <div className="hm-space-settings-wide"><SpaceAutomaticPolicy snapshot={snapshot} session={session} /></div>
    {/* #2915: a local deployment has no token, grant or account, so a space has no Access section (docs/LOCAL_MODE.md). */}
    {localCaller(session()) ? null : <div data-settings-section="access" tabIndex={-1}><Access section={snapshot.sections.settingsAccess} session={session} /></div>}
    {recovery ? <SpaceRecovery snapshot={snapshot} session={session} maintenance={<Maintenance snapshot={snapshot} session={session} gc={gc} />} /> : null}
  </div>;
}

export function settingsModule({ session, readTokens, transfer, notify, navigate, focus = createSectionFocus() }) {
  const store = createRulesStore(), receipts = createReceiptStore(), gc = createGcStore();
  return {
    settingsTree: true,
    readers: { ...settingsReaders(session, readTokens), settingsBank: { tab: 'settings', read: ctx => ctx.call('bank_list') },
      ...recoveryReaders, recoveryBackups: { tab: 'settings', read: async ctx => {
        const caller = session();
        if (permitted(caller, 'write')) return ctx.call('backup_list');
        if (caller?.auth_mode === 'browser' && permitted(caller, 'read')) {
          const current = await ctx.call('space_info');
          if (current?.status === 'ok' && current.kind === 'personal') return ctx.call('backup_list');
        }
        return { status: 'unauthorized' };
      } } },
    // #2121: Settings shows no ontology. The ontology actions stay registered for the contextual
    // Memory Vault and Documents views, which keep their own readers (long/index.jsx).
    actions: { ...recoveryActions({ transfer, receipts, notify, navigate, session }),
      ...descriptionActions(session), ...maintenanceActions(session, gc), ...automaticPolicyActions(session), ...ontologyActions(session),
      settingsSaveRules: { allowed: () => canEditRules(session()), run: ctx => store.save(ctx, session) } },
    slots: { alerts: snapshot => <RecoveryReceipt snapshot={snapshot} receipts={receipts} />,
      settings: (snapshot, context) => <Settings snapshot={snapshot} store={store} session={session} recovery treeContext={context} gc={gc} focus={focus} /> },
  };
}
