import React, { useEffect, useRef, useState } from 'react';
import {
  Badge, Banner, Button, EmptyState,
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@lesur-ai/hivemind-ui';
import { Loading, text } from '../space-primitives.jsx';
import { bankBuiltOn, bankPurpose, bankFileGroups, bankFileSize as size } from './bank-guide.js';
import { useShelfFill } from './shelf.js';

const fileTime = value => typeof value === 'string' && Number.isFinite(Date.parse(value)) ? value : null;
function ago(value, now = Date.now()) {
  const at = value ? Date.parse(value) : NaN;
  if (!Number.isFinite(at)) return 'Not recorded';
  const minutes = Math.round((now - at) / 60000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} days ago`;
}

function failureText(result) {
  return text(typeof result?.message === 'string' && result.message.trim()
    ? result.message : 'The selected file could not be read. Try again.');
}

// The open bank file, read in place beside the list (Product Designer, 2026-11-17), as in the LONG archives.
function BankFileReader({ file, files, inventory, snapshot }) {
  const [stored, setRead] = useState(null);
  const read = stored?.filename === file.filename ? stored : { state: 'loading', result: null };
  const revision = useRef(0);
  const waitingForAction = useRef(false);
  const epoch = snapshot.identity.epoch;
  const required = bankBuiltOn(file.filename);
  const purpose = bankPurpose(file.filename);
  const updated = fileTime(read.result?.last_modified);
  const builtOn = required.length && required.every(name => files.some(item => item.filename === name))
    ? (file.filename === 'activeContext.md' ? 'projectbrief.md and the three context files' : required.join(', ')) : '';

  const load = async () => {
    // The controller serializes actions by name. If this drawer reopened while
    // its previous bank_read is settling, wait instead of showing a false error.
    if (!snapshot.actions.readBankFile?.enabled) {
      waitingForAction.current = true;
      return;
    }
    waitingForAction.current = false;
    const ticket = ++revision.current;
    // While refreshing, keep the previously read text and date together.
    setRead(previous => previous?.filename === file.filename && previous.state === 'ready'
      ? previous : { filename: file.filename, state: 'loading', result: null });
    const result = await snapshot.act('readBankFile', file.filename);
    if (revision.current !== ticket || snapshot.identity.epoch !== epoch) return;
    setRead(result?.status === 'ok' && result.filename === file.filename
      ? { filename: file.filename, state: 'ready', result }
      : { filename: file.filename, state: 'error', result });
  };

  // The inventory keeps its identity while loading or stale. A successful
  // refresh replaces it even if the listed timestamp is unchanged.
  useEffect(() => {
    void load();
    return () => { revision.current += 1; };
  }, [file.filename, epoch, inventory]);

  useEffect(() => {
    if (waitingForAction.current && snapshot.actions.readBankFile?.enabled) void load();
  }, [snapshot.actions.readBankFile?.enabled]);

  const html = read.state === 'ready' && typeof window.renderMarkdown === 'function'
    ? window.renderMarkdown(read.result.content) : '';
  return <>
    <div className="hm-mid-reader-head">
      <div className="hm-mid-reader-titleline">
        <h3>{file.filename}</h3>
        {file.filename === 'activeContext.md' ? <Badge color="purple">Start here</Badge> : null}
      </div>
      <p className="hm-mid-reader-meta">Memory Bank file{read.state === 'ready' ? <> · Updated <span title={updated || undefined}>{ago(updated)}</span></> : null}
        {Number.isFinite(file.size) ? <> · {size(file.size)}</> : null}</p>
      {purpose ? <p className="hm-mid-reader-purpose">{purpose}</p> : null}
    </div>
    <div className="hm-space-mid-drawer">
      {builtOn ? <p className="hm-space-mid-built-on"><span>Built on</span> {builtOn}</p> : null}
      {read.state === 'loading' ? <Loading>Loading {file.filename}…</Loading>
        : read.state === 'error' ? <Banner status="danger" title={`Couldn’t read ${file.filename}`}>
          <p>{failureText(read.result)}</p>
          <span className="hm-space-base-hit"><Button variant="secondary" size="sm" onClick={() => { void load(); }}>Retry</Button></span>
        </Banner>
      : <div className="hm-space-mid-markdown hm-markdown" data-document-content="" dangerouslySetInnerHTML={{ __html: html }} />}
    </div>
  </>;
}

export function MidReader({ section, snapshot }) {
  const [chosen, setOpenFile] = useState(null);
  const files = bankFileGroups(section?.data?.files).flatMap(group => group.rows);
  const groups = bankFileGroups(section?.data?.files);
  // The chosen file while it exists, else the file to start from: activeContext.md, else the first one.
  const openFile = (chosen && files.find(file => file.filename === chosen.filename))
    || files.find(file => file.filename === 'activeContext.md') || files[0] || null;
  const shelf = useShelfFill();

  if (!section || section.status === 'idle' || (section.status === 'loading' && !section.data)) {
    return <section className="hm-space-mid" aria-label="MID Memory Bank">
      <Loading>Loading bank files…</Loading>
    </section>;
  }
  if (['error', 'unauthorized'].includes(section.status) && !section.data) {
    return <section className="hm-space-mid" aria-label="MID Memory Bank">
      <Banner status={section.status === 'unauthorized' ? 'warning' : 'danger'} title="Couldn’t load the Memory Bank">
        <p>The file list is unavailable. Refresh the Space or check access.</p>
        <span className="hm-space-base-hit"><Button variant="secondary" size="sm" onClick={() => { void snapshot.refresh().catch(() => {}); }}>Retry</Button></span>
      </Banner>
    </section>;
  }
  return <section className="hm-space-mid" aria-label="MID Memory Bank" data-mid-reader="">
    {section.status === 'loading' ? <p role="status">Refreshing Memory Bank files…</p> : null}
    {section.status === 'stale' ? <Banner status="warning" title="Showing the last available file list">
      <span className="hm-space-base-hit"><Button variant="secondary" size="sm" onClick={() => { void snapshot.refresh().catch(() => {}); }}>Retry</Button></span>
    </Banner> : null}
    {!files.length ? <EmptyState headingLevel={3} title="The Memory Bank is empty" description="It fills after the first consolidation of SHORT notes." /> : null}
    {files.length ? <div ref={shelf} className="hm-archive-shelf hm-mid-shelf">
      <div className="hm-archive-shelf-list">
        <Table aria-label="Memory Bank files">
          <TableHeader><TableRow><TableHead>File</TableHead><TableHead align="end">Size</TableHead><TableHead>Updated</TableHead></TableRow></TableHeader>
          <TableBody>
            {groups.map(group => <React.Fragment key={group.id}>
              <TableRow data-mid-group=""><TableCell colSpan={3}><span className="hm-space-mid-group">
                <strong>{group.title}</strong><span>{group.hint}</span>
              </span></TableCell></TableRow>
              {group.rows.map(file => <TableRow key={file.filename} data-mid-file={file.filename}
                aria-label={`Read ${file.filename}`} selected={openFile?.filename === file.filename}
                aria-current={openFile?.filename === file.filename ? 'true' : undefined}
                onActivate={() => setOpenFile(file)}>
                <TableCell><span className="hm-space-mid-file">
                  <span className="hm-space-mid-file-name">{file.filename}</span>
                  {file.filename === 'activeContext.md' ? <Badge color="purple">Start here</Badge> : null}
                </span></TableCell>
                <TableCell align="end">{size(file.size)}</TableCell>
                <TableCell>{fileTime(file.last_modified)
                  ? <span title={file.last_modified}>{ago(file.last_modified)}</span>
                  : <span className="hm-space-mid-date-unknown">Not recorded</span>}</TableCell>
              </TableRow>)}
            </React.Fragment>)}
          </TableBody>
        </Table>
        <p className="hm-space-mid-end">Existing files change when needed.</p>
      </div>
      <div className="hm-archive-shelf-reader" aria-live="polite">
        {openFile ? <BankFileReader key={`${snapshot.identity.spaceId}:${snapshot.identity.epoch}:${openFile.filename}`}
          file={openFile} files={files} inventory={section.data} snapshot={snapshot} /> : null}
      </div>
    </div> : null}
  </section>;
}
