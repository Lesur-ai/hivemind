import { documentaryActions } from '../documentary.js';

// One-file adapter to the existing native batch job engine. No legacy plan/apply
// consumer, token or automatic mutation retry. The frame supplies the session.
const states = new Set(['queued', 'running', 'succeeded', 'failed', 'cancelled', 'skipped', 'changed_skipped', 'held']);
export function jobResult(result) {
  if (result?.transport_unconfirmed) return { status: 'unknown' };
  if (['access_denied', 'auth17_ticket_denied'].includes(result?.code)) return { status: 'refused' };
  if (result?.code === 'auth17_session_unavailable') return { status: 'unavailable', message: 'This LONG function is not available on this server yet.' };
  if (result?.code === 'auth17_remote_unqualified') return { status: 'unavailable', message: 'This action requires the embedded LONG destination. Ask an operator to review the space binding.' };
  if (result?.status === 'changed_skipped') return { status: 'changed_skipped', job_id: result.job_id,
    message: 'A different document already uses this source path. Select Replace an existing document to replace it explicitly.' };
  if (result?.status === 'held') return { status: 'held', job_id: result.job_id,
    message: result.error === 'auth17_ticket_unavailable'
      ? 'Core has not confirmed the indexing outcome. Inspect Activity and the catalogue before submitting again.'
      : 'This job is on hold. Inspect Activity before submitting again.' };
  if (states.has(result?.status)) return { status: result.status, job_id: result.job_id,
    ...(result.status === 'failed' ? { message: result.error || 'Inspect the job error in Activity before submitting again.' } : {}) };
  if (['queue_full'].includes(result?.status)) return { status: 'failed', message: result.message };
  return { status: 'unknown' };
}

// Documentary rights come from the documentary status the Overview already reads.
// Whichever graph the header shows never replaces them (shared helper, see documentary.js).
export { documentaryActions };

export function archiveReindexAvailable(data) {
  return data?.status === 'ok' && data.archive === true && data.reachable === true
    && data.embedding_collection?.state === 'reindex_required'
    && data.portal_actions?.long_archive_reindex === true;
}

export function createArchiveReindex() {
  let sent = false;
  return { async run(context) {
    if (!context.isCurrent() || context.route.tab !== 'memory' || context.route.tier !== 'long') return { status: 'refused' };
    if (sent) return { status: 'unknown' };
    let status;
    try { status = await context.call('graph_status', { archive: true }); }
    catch { return { status: 'refused' }; }
    if (!context.isCurrent() || status?.space_id !== context.identity.spaceId || !archiveReindexAvailable(status)) return { status: 'refused' };
    sent = true;
    try {
      const result = await context.call('long_archive_reindex');
      if (!context.isCurrent() || result?.transport_unconfirmed) return { status: 'unknown' };
      if (result?.status === 'ok' && result.phase === 'verified' && result.activated === true && result.active_state === 'ready') {
        sent = false;
        return { status: 'ok' };
      }
      if (result?.status === 'error' && result.activated === false) {
        sent = false; // A proven failure permits a later explicit, freshly authorized request.
        return { status: 'failed', reason: result.reason };
      }
      return { status: 'unknown' };
    } catch { return { status: 'unknown' }; }
  } };
}

export function createLongJobActions({ snapshot }) {
  const sent = new Set();
  const allowed = operation => documentaryActions(snapshot())?.[operation] === true;
  const scope = context => snapshot()?.identity === context.identity && context.isCurrent();
  return {
    longUpload: { allowed: () => allowed('long_ingest_async'), async run(context, { file, sourcePath, replace = false } = {}) {
      if (!scope(context) || !allowed('long_ingest_async')) return { status: 'refused' };
      if (!globalThis.crypto?.subtle) return { status: 'invalid', message: 'Open the Portal over a secure connection before uploading.' };
      if (!file || typeof file.arrayBuffer !== 'function' || file.size < 1 || file.size > 45 * 1024 * 1024
          || typeof sourcePath !== 'string' || !sourcePath.trim() || typeof replace !== 'boolean') return { status: 'invalid', message: 'Choose a non-empty document and a stable source path.' };
      const bytes = new Uint8Array(await file.arrayBuffer());
      const sha256 = [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(value => value.toString(16).padStart(2, '0')).join('');
      const source = sourcePath.trim();
      const key = JSON.stringify([source, sha256, replace]);
      if (!scope(context)) return { status: 'stale' };
      if (sent.has(key)) return { status: 'unknown', message: 'This document was already submitted from this view. Inspect its existing job before submitting again.' };
      let binary = '';
      for (let offset = 0; offset < bytes.length; offset += 32768) binary += String.fromCharCode(...bytes.subarray(offset, offset + 32768));
      if (!scope(context) || !allowed('long_ingest_async')) return { status: 'refused' };
      sent.add(key); // A dropped response cannot cause a repeat dispatch.
      let result;
      try { result = await context.call('long_ingest_async', { documents: [{ filename: file.name, source_path: source,
        sha256, content_base64: btoa(binary) }], options: { replace_existing: replace } }); }
      catch { return { status: 'unknown' }; }
      if (!scope(context)) return { status: 'unknown' };
      if (result?.items?.length === 1) return jobResult(result.items[0]);
      return jobResult(result);
    } },
    longReindex: { allowed: () => allowed('long_reindex'), async run(context) {
      if (!scope(context) || !allowed('long_reindex')) return { status: 'refused' };
      if (sent.has('reindex')) return { status: 'unknown' };
      sent.add('reindex');
      try {
        const result = await context.call('long_reindex');
        if (!scope(context) || result?.transport_unconfirmed) return { status: 'unknown' };
        if (result?.status === 'ok' && result.phase === 'verified' && result.activated === true) return { status: 'ok', message: 'The rebuilt embedding projection is active and verified.' };
        if (result?.status === 'error' && result.activated === false && typeof result.reason === 'string') return { status: 'failed', message: `Reindex did not complete: ${result.reason}. Inspect the operation before repeating it.` };
        return jobResult(result);
      } catch { return { status: 'unknown' }; }
    } },
    longCheckJob: { async run(context, { jobId } = {}) {
      if (!scope(context) || typeof jobId !== 'string' || !jobId) return { status: 'stale' };
      try { return jobResult(await context.call('long_ingest_status', { job_id: jobId })); }
      catch { return { status: 'unknown' }; }
    } },
  };
}
