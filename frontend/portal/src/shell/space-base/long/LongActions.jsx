import React, { useState } from 'react';
import { activityHash } from '../activity-route.js';
import { Banner, Button, Checkbox, Dialog, DialogClose, Field, FileUpload, Input, Link, Spinner } from '@lesur-ai/hivemind-ui';
import { documentaryActions } from './job-actions.js';

// Keep base64 plus the JSON frame within the existing Portal body budget.
const MAX_UPLOAD = 45 * 1024 * 1024;

const sameIdentity = (snapshot, store) => snapshot.identity === store.snapshot()?.identity;

/**
 * Upload and Reindex, at the end of the catalogue's single toolbar (#1946). The Space frame owns
 * the transport/session; this component owns only a gesture. Its outcome is handed to
 * `onFeedback`, shown under the toolbar by `LongFeedback`. Activity and the graph keep one entry
 * each elsewhere: the status line and the frame's graph preview.
 */
export function LongActions({ snapshot, store, onFeedback }) {
  const [dialog, setDialog] = useState(null), [files, setFiles] = useState([]);
  const [path, setPath] = useState(''), [replace, setReplace] = useState(false);
  const [busy, setBusy] = useState(false);
  const actions = documentaryActions(snapshot);
  const upload = actions?.long_ingest_async === true, reindex = actions?.long_reindex === true;
  const open = kind => { setDialog(kind); setFiles([]); setPath(''); setReplace(false); };
  async function submit() {
    if (busy) return;
    setBusy(true);
    let result;
    try {
      result = await snapshot.act(dialog === 'upload' ? 'longUpload' : 'longReindex',
        dialog === 'upload' ? { file: files[0], sourcePath: path.trim(), replace } : {});
    } catch { result = { status: 'unknown' }; }
    if (!sameIdentity(snapshot, store)) return;
    onFeedback(result); setDialog(null); setFiles([]); setBusy(false);
  }
  return <>
    {upload || reindex ? <span className="hm-ldocs-actions" role="group" aria-label="LONG actions">
      {upload ? <Button variant="secondary" size="sm" onClick={() => open('upload')}>Upload document…</Button> : null}
      {reindex ? <Button variant="secondary" size="sm" onClick={() => open('reindex')}>Reindex…</Button> : null}
    </span> : null}
    <Dialog open={dialog !== null} title={dialog === 'upload' ? 'Upload LONG document' : 'Reindex LONG'}
      onOpenChange={value => { if (!value && !busy) setDialog(null); }}
      // #2915: a local deployment has no session; the page context says so (admin-api.js deploymentIsLocal).
      description={dialog === 'upload' ? (globalThis.deploymentIsLocal?.() ? 'Submit a canonical document to this space.'
        : 'Submit a canonical document to this space using your current session.')
        : 'Rebuild the existing embedding projection. This may take time; keep this page open and inspect the result before repeating it.'}
      footer={<div className="hm-ldocs-job-footer"><DialogClose disabled={busy}>Cancel</DialogClose><Button disabled={busy || dialog === 'upload' && (!files.length || !path.trim())}
        onClick={submit}>{busy ? 'Submitting…' : dialog === 'upload' ? 'Submit document' : 'Reindex'}</Button></div>}>
      {dialog === 'upload' ? <div className="hm-ldocs-reader">
        <Field label="Document" description="Maximum file size: 45 MiB."><FileUpload files={files} maxSize={MAX_UPLOAD} disabled={busy} onFilesChange={selected => {
          setFiles(selected); if (!path && selected[0]) setPath(selected[0].name);
        }} /></Field>
        <Field label="Stable source path" description="Identifies future submissions of this document."><Input aria-label="Stable source path" placeholder="manuals/project.md" value={path} disabled={busy} onChange={event => setPath(event.target.value)} /></Field>
        <Checkbox label="Replace an existing document at this source path" checked={replace} disabled={busy} onCheckedChange={setReplace} />
      </div> : null}
    </Dialog>
  </>;
}

/** The outcome of the last submission, under the toolbar; its job stays inspectable in Activity. */
export function LongFeedback({ snapshot, store, feedback, onFeedback }) {
  const [busy, setBusy] = useState(false);
  async function check() {
    setBusy(true);
    const result = await snapshot.act('longCheckJob', { jobId: feedback.job_id });
    if (sameIdentity(snapshot, store)) { onFeedback(result); setBusy(false); }
  }
  return <>
    {feedback ? <Banner status={feedback.status === 'succeeded' || feedback.status === 'ok' ? 'success'
      : ['failed', 'refused', 'invalid', 'unavailable'].includes(feedback.status) ? 'danger' : 'warning'}
      title={feedback.status === 'succeeded' ? 'LONG indexing complete' : feedback.status === 'ok' ? 'Reindex complete'
        : ['queued', 'running'].includes(feedback.status) ? 'Document submitted'
          : feedback.status === 'unavailable' ? 'Action unavailable' : feedback.status === 'refused' ? 'Action not permitted' : feedback.status === 'invalid' ? 'Check the document'
            : feedback.status === 'failed' ? 'LONG job failed' : feedback.status === 'cancelled' ? 'Job cancelled'
              : ['skipped', 'changed_skipped'].includes(feedback.status) ? 'Document was not changed' : 'Outcome needs checking'}
      actions={feedback.job_id ? <Button variant="secondary" size="sm" disabled={busy} onClick={check}>Check job</Button> : null}>
      {feedback.message || (['queued', 'running'].includes(feedback.status) ? 'Indexing is still in progress. Check the job to see its result.'
        : feedback.status === 'succeeded' ? 'The document is indexed in LONG. Refresh the catalogue to view it.'
          : feedback.status === 'refused' ? 'Your current rights do not permit this action. Submitted work remains inspectable in Activity.'
            : 'Inspect Activity and the document catalogue before submitting again. Missing job history after restart does not establish the result.')}
      {busy ? <Spinner label="Checking job" /> : null}
      <Link href={activityHash(snapshot.identity.spaceId, { source: 'documents', family: 'indexing', job: feedback.job_id })}>View in Activity</Link>
    </Banner> : null}
  </>;
}
