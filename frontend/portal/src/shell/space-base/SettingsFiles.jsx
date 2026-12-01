import React, { useEffect, useRef, useState } from 'react';
import { Banner, Button, Card, Field, Textarea } from '@lesur-ai/hivemind-ui';
import { readDraft, writeDraft } from '../sessionDrafts.js';
import { HitInput } from '../HitInput.jsx';
import { canEditDescription, MAX_DESCRIPTION_CHARS, MAX_DISPLAY_NAME_CHARS } from './settings-files.js';

// #1612: the space description, edited with the existing tool next to the rules
// editor. #2120: MID file content is managed only by consolidation; Settings no
// longer offers direct file creation, editing or deletion.
function useAlive() {
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);
  return alive;
}

export function SpaceDisplayName({ snapshot, session }) {
  const alive = useAlive();
  const metadata = snapshot.sections.metadata?.data;
  const current = metadata?.display_name || '';
  const id = snapshot.identity.spaceId;
  const [draft, setDraft] = useState(null), [busy, setBusy] = useState(false), [error, setError] = useState('');
  if (!metadata || !canEditDescription(session())) return null;
  const close = () => { setDraft(null); setError(''); };
  const save = async () => {
    setBusy(true); setError('');
    const result = await snapshot.act('settingsSaveDisplayName', { displayName: draft });
    if (!alive.current) return;
    setBusy(false);
    if (result.status === 'ok') { close(); void snapshot.refresh().catch(() => {}); }
    else setError(result.message || 'The display name was not saved.');
  };
  return <Card headingLevel={2} title="Display name"
    description={`Shown in the Portal. Links continue to use ${id}.`}
    action={draft === null ? <Button variant="secondary" size="sm" aria-label="Edit display name" onClick={() => setDraft(current)}>Edit</Button> : null}>
    {draft === null ? <p>{current || id}</p> : <div className="hm-rules-form">
      {error ? <Banner status="danger" title="Display name not saved" announce>{error}</Banner> : null}
      <Field label="Space display name" description="Leave blank to display the space ID.">
        <HitInput value={draft} maxLength={MAX_DISPLAY_NAME_CHARS} readOnly={busy} onChange={event => setDraft(event.target.value)} />
      </Field>
      <div className="hm-space-settings-actions"><Button variant="ghost" size="sm" disabled={busy} onClick={close}>Cancel</Button>
        <Button variant="primary" size="sm" disabled={busy || draft.trim() === current} onClick={() => { void save(); }}>{busy ? 'Working…' : 'Save display name'}</Button>
      </div>
    </div>}
  </Card>;
}

export function SpaceDescription({ snapshot, session }) {
  const alive = useAlive();
  const current = snapshot.sections.metadata?.data?.description;
  const user = session()?.user_id, space = snapshot.identity.spaceId;
  const [draft, setDraft] = useState(() => readDraft(user, space, 'description')), [busy, setBusy] = useState(false), [error, setError] = useState('');
  useEffect(() => { if (draft !== null) writeDraft(user, space, 'description', draft); }, [user, space, draft]);
  if (!canEditDescription(session()) || typeof current !== 'string') return null;
  const close = () => { writeDraft(user, space, 'description', null); setDraft(null); setError(''); };
  const save = async () => {
    setBusy(true); setError('');
    const result = await snapshot.act('settingsSaveDescription', { description: draft });
    if (!alive.current) return;
    setBusy(false);
    if (result.status === 'ok') { close(); void snapshot.refresh().catch(() => {}); } else setError(result.message || 'The description was not saved.');
  };
  return <Card headingLevel={2} title="Description" description="Shown in the Spaces list and the space header."
    action={draft === null ? <Button variant="secondary" size="sm" aria-label="Edit description" onClick={() => setDraft(current)}>Edit</Button> : null}>
    {draft === null ? <p>{current || <span className="hm-space-settings-muted">No description.</span>}</p> : <div className="hm-rules-form">
      {error ? <Banner status="danger" title="Description not saved" announce>{error}</Banner> : null}
      <Field label="Space description"><Textarea value={draft} minRows={3} maxLength={MAX_DESCRIPTION_CHARS + 1} readOnly={busy} onChange={event => setDraft(event.target.value)} /></Field>
      <div className="hm-space-settings-actions"><Button variant="ghost" size="sm" disabled={busy} onClick={close}>Cancel</Button>
        <Button variant="primary" size="sm" disabled={busy || !draft.trim() || draft.length > MAX_DESCRIPTION_CHARS || draft === current} onClick={() => { void save(); }}>{busy ? 'Working…' : 'Save description'}</Button></div>
    </div>}
  </Card>;
}
