import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ArrowLeftIcon, Badge, Banner, Button, ClockIcon, Dialog, EmptyState, Icon, Input, InputGroup, Kbd,
  MagnifyingGlassIcon, Spinner, Tooltip, XIcon } from '@lesur-ai/hivemind-ui';
import { DOCUMENTS_READER, VAULT_READER, graphState } from './model.js';
import { GraphSpinner } from './SpaceGraph.jsx';
import { QUESTION_SCOPES, forgetHistory, historyOwner, questionInput, readHistory, recentQuestions, rememberQuestion,
  scopeName, suggestions, writeHistory } from './questions.js';
import './knowledge.css';

const sourceTitle = source => source.filename || source.path || 'Source';
const stamp = value => {
  const date = value ? new Date(value) : null;
  return date && Number.isFinite(date.getTime()) ? date.toLocaleString('en-GB', { timeZone: 'UTC' }) + ' UTC' : value;
};

// "Ask about this concept" from a graph explorer fills the header question of the same space.
const asks = new EventTarget();
export function askSpace(spaceId, query) {
  asks.dispatchEvent(new CustomEvent('ask', { detail: { spaceId, query } }));
}
const openAsk = spaceId => asks.dispatchEvent(new CustomEvent('open', { detail: { spaceId } }));
const refused = view => view.sections.metadata?.status === 'unauthorized' || view.sections.graph?.status === 'unauthorized';
const askable = view => !refused(view) && !!view.actions.graphQuestion?.enabled;
// The triggers stay enabled while the palette's own question is pending (#2772 A2): reopening shows its loader, then its
// answer, and closing during the search can return focus to them. A new question still waits for that one (`askable`).
const openable = view => !refused(view) && !!(view.actions.graphQuestion?.enabled || view.actions.graphQuestion?.pending);
// Whichever trigger is mounted: the header field above 600px, the Back row's icon button at 600px or less (D1).
const TRIGGER = '[aria-haspopup="dialog"][aria-label="Ask this space"]';

// The Portal's phone breakpoint (Overview, space-frame.css): the header has no room for the field row there.
const NARROW = '(max-width:600px)';
function useNarrow() {
  const [narrow, setNarrow] = useState(() => matchMedia(NARROW).matches);
  useEffect(() => {
    const query = matchMedia(NARROW), update = () => setNarrow(query.matches);
    update(); query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);
  return narrow;
}

/**
 * The phone's way in (#2701 decision D1): at 600px or less the header has no field row; an icon button at the end of
 * the Back row opens the same palette. Only one of the two triggers is mounted at a time.
 */
export function SpaceAskButton({ snapshot }) {
  const narrow = useNarrow();
  if (!narrow) return null;
  return <span className="hm-space-base-hit">
    <Tooltip content="Ask this space" trigger={<Button variant="ghost" size="icon-sm" aria-label="Ask this space"
      aria-haspopup="dialog" aria-keyshortcuts={MAC ? 'Meta+K' : 'Control+K'} disabled={!openable(snapshot)}
      onClick={() => openAsk(snapshot.identity.spaceId)}><Icon icon={MagnifyingGlassIcon} /></Button>} />
  </span>;
}

function Answer({ receipt, openSource, exploreRelations }) {
  const { answer, corpora, sources } = receipt;
  const cited = answer.status === 'ok'
    ? answer.citations.map(number => sources.find(source => source.number === number))
    : sources;
  const missing = corpora.filter(item => item.status === 'unavailable').map(item => scopeName(item.scope));
  const empty = corpora.filter(item => item.status === 'empty' && !item.partial).map(item => scopeName(item.scope));
  const partial = corpora.some(item => item.partial);
  const noContext = answer.status === 'insufficient' && empty.length === corpora.length && !partial;
  return <>
    <section className="hm-knowledge-answer" aria-label="Question and answer">
      {noContext ? <EmptyState headingLevel={4} title="No relevant context returned"
        description="No matching passages were returned from the selected sources."
        actions={exploreRelations ? <Button variant="secondary" onClick={exploreRelations}>Explore relations</Button> : undefined} />
        : <div className="hm-knowledge-reply">
        <h4>Answer</h4>
        {answer.status === 'ok' ? <p>{answer.text}</p>
          : <p>{answer.status === 'insufficient' ? 'Not enough evidence to answer this question.' : 'Could not generate an answer. Try again.'}</p>}
        </div>}
      {!noContext && (missing.length || empty.length || partial) ? <p className="hm-knowledge-muted">
        {missing.length ? `${missing.join(' and ')} unavailable. ` : ''}
        {empty.length ? `No matching passages in ${empty.join(' or ')}. ` : ''}
        {partial ? 'Some matching context could not be retrieved.' : ''}
      </p> : null}
      {cited.length ? <section className="hm-knowledge-sources" aria-label="Sources">
        <h4>Sources</h4>
        <ul>{cited.map(source => <li key={source.number}>
          <Button variant="ghost" size="sm" onClick={() => openSource(source)}>
            [{source.number}] {sourceTitle(source)}
          </Button>
          <Badge color={source.scope === 'mid_archive' ? 'teal' : 'orange'}>{scopeName(source.scope)}</Badge>
        </li>)}</ul>
      </section> : null}
    </section>
  </>;
}


/** Search only the corpus represented by the open graph. The explorer owns this
 * panel's lifetime, including its answer and any opened citation. */
export function GraphQuestion({ snapshot, scope, onGraph }) {
  const [question, setQuestion] = useState('');
  const [result, setResult] = useState(null);
  const [source, setSource] = useState(null);
  const [busy, setBusy] = useState(false);
  const input = useRef(null);
  const sourceHeading = useRef(null);
  useEffect(() => { if (source) sourceHeading.current?.focus(); }, [source]);
  const graphCallback = useRef(onGraph);
  graphCallback.current = onGraph;
  function clearAnswer() {
    setResult(null); setSource(null); onGraph(null);
  }
  const otherPending = !busy && snapshot.actions.graphQuestion?.pending;
  const title = scope === 'mid_archive' ? 'Ask the Memory Vault' : 'Ask the documents';
  const request = questionInput({ query: question, scopes: [scope] });
  async function submit(event) {
    event.preventDefault();
    if (!request || busy || !askable(snapshot)) return;
    input.current?.focus();
    clearAnswer(); setBusy(true);
    try {
      const receipt = await snapshot.act('graphQuestion', request);
      if (receipt?.status !== 'stale') {
        setResult(receipt);
        graphCallback.current(receipt?.answerGraph ?? null);
      }
    } catch {
      setResult({ status: 'error' });
    } finally {
      setBusy(false);
    }
  }
  return <section className="hm-space-graph-question" aria-label={title}>
    <div className="hm-space-graph-response" aria-live="polite">
      {busy || otherPending ? <p className="hm-knowledge-pending" role="status"><Spinner decorative size="sm" />{otherPending ? 'Another question is being answered…' : 'Preparing a sourced answer…'}</p>
        : result ? <>
          <span className="hm-space-graph-dismiss"><Button variant="ghost" size="icon-md" aria-label="Dismiss answer"
            onClick={() => { clearAnswer(); input.current?.focus(); }}><Icon icon={XIcon} /></Button></span>
          {source ? <>
            <Button variant="ghost" size="sm" onClick={() => { setSource(null); input.current?.focus(); }}><Icon icon={ArrowLeftIcon} />Back to answer</Button>
            <h4 ref={sourceHeading} tabIndex={-1}>{sourceTitle(source)}</h4><Source source={source} />
          </> : result.status === 'ok' ? <Answer receipt={result} openSource={setSource} />
            : <Banner status="warning" title={result.status === 'unauthorized' ? 'Graph access unavailable'
              : result.status === 'busy' ? 'Answer service is busy' : 'Could not search this graph'}>
              {result.status !== 'unauthorized' && 'Try again in a moment.'}
            </Banner>}
        </> : null}
    </div>
    <form onSubmit={submit}>
      <h3>{title}</h3>
      <label><Input ref={input} aria-label="Question" placeholder="Ask about an entity, a fact or a relation…"
        maxLength={4000} value={question} readOnly={busy} onChange={event => {
          setQuestion(event.target.value); clearAnswer();
        }} /></label>
      <Button type="submit" variant="primary" disabled={!request || busy || !askable(snapshot)}>Ask question</Button>
    </form>
  </section>;
}

function Source({ source }) {
  return <div className="hm-knowledge-source">
    {source.scope === 'mid_archive' ? <Badge color="teal">Historical capture</Badge> : <Badge color="orange">Document</Badge>}
    {source.path ? <p>{source.path}</p> : null}
    {source.capturedAt ? <p>Captured {stamp(source.capturedAt)}</p> : null}
    {source.ingestedAt ? <p>Indexed {stamp(source.ingestedAt)}</p> : null}
    {source.passage ? <p className="hm-knowledge-passage">{source.passage}</p> : <p>No passage returned for this source.</p>}
    {source.scope === 'mid_archive' ? <p className="hm-knowledge-muted">Historical evidence, not the current MID file.</p> : null}
  </div>;
}

const FOLD_MS = 180;
const MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || '');
/** The loader: the space's own graph in miniature, turning in 3D while the answer is prepared. */
function AskLoader({ snapshot }) {
  const metadata = snapshot.sections.metadata;
  const vault = graphState(snapshot.sections[VAULT_READER], metadata), documents = graphState(snapshot.sections[DOCUMENTS_READER], metadata);
  const view = [vault, documents].find(state => state.kind === 'ready' && state.view.nodes.length > 2)?.view || null;
  return <GraphSpinner view={view} />;
}

/** Glides its height to its content's, so a view replacing another never jumps (Product Designer, 2026-11-17). */
function SmoothHeight({ children }) {
  const inner = useRef(null);
  const [height, setHeight] = useState(null);
  useLayoutEffect(() => {
    const element = inner.current;
    const measure = () => setHeight(element.offsetHeight);
    measure();
    const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(measure) : null;
    observer?.observe(element);
    return () => observer?.disconnect();
  }, []);
  return <div className="hm-ask-smooth" style={height === null ? undefined : { height }}><div ref={inner}>{children}</div></div>;
}

/**
 * The space-level question (Product Designer decisions, 2026-11-17): a field in the Space header, the same on every
 * tab, opens a command panel (click, Enter, or Cmd/Ctrl + K). The panel holds a large field, the recent questions,
 * suggested questions, a turning graph while the Memory Vault and Documents are asked together, then the answer.
 * Each source says which memory it came from.
 */
export function SpaceAsk({ snapshot, session = () => null }) {
  // One authenticated Space mount owns a question: a different space, owner or session starts empty.
  const { spaceId, epoch, sessionGeneration } = snapshot.identity;
  const owner = historyOwner(session());
  return <Ask key={`${spaceId}:${epoch}:${sessionGeneration}:${owner}`} snapshot={snapshot} owner={owner} />;
}

function Ask({ snapshot, owner }) {
  const [question, setQuestion] = useState('');
  const [answer, setAnswer] = useState(null);
  const [open, setOpen] = useState(false);
  const [source, setSource] = useState(null);
  const [busy, setBusy] = useState(false);
  const [history, setHistory] = useState(() => readHistory(owner, snapshot.identity.spaceId));
  // When the answer arrives, the loader folds up first, then the answer unfolds (Product Designer, 2026-11-17). The fold
  // starts in the same update that ends the search (#2772 B): the loader stays mounted and leaves, and the answer is
  // mounted once, after it.
  const [folding, setFolding] = useState(false);
  useEffect(() => {
    if (!folding) return undefined;
    const timer = setTimeout(() => setFolding(false), FOLD_MS);
    return () => clearTimeout(timer);
  }, [folding]);
  const revision = useRef(0);
  const input = useRef(null);
  const panel = useRef(null);
  const current = useRef(snapshot);
  current.current = snapshot;
  const narrow = useNarrow();
  const authorized = !refused(snapshot);
  const enabled = askable(snapshot);
  const triggerable = openable(snapshot);
  const visible = open && authorized;
  useEffect(() => () => { revision.current++; }, []);
  // Losing access resets everything, the question included (#2701 D5). The palette stays mounted and closes, so its
  // exit motion plays.
  useEffect(() => {
    if (authorized) return undefined;
    revision.current++; setAnswer(null); setSource(null); setOpen(false); setBusy(false); setFolding(false); setQuestion('');
    // The recent questions go too, from memory and from the tab's storage.
    setHistory([]); forgetHistory(snapshot.identity.spaceId);
    return undefined;
  }, [authorized]);
  // Once the palette has left, focus goes to the trigger mounted at that moment (#2772 A1): the one that opened it may
  // have been replaced meanwhile, when the window crossed 600px. With lost access, or no usable trigger, focus goes to
  // the Space title: not the page, nor a disabled trigger (D2).
  const wasVisible = useRef(false);
  useEffect(() => {
    if (visible) { wasVisible.current = true; return undefined; }
    if (!wasVisible.current) return undefined;
    wasVisible.current = false;
    let frame = requestAnimationFrame(function land() {
      if (panel.current?.isConnected) { frame = requestAnimationFrame(land); return; }
      const base = document.querySelector(`[data-space-base="${CSS.escape(snapshot.identity.spaceId)}"]`);
      const trigger = authorized ? base?.querySelector(TRIGGER) : null;
      (trigger && !trigger.disabled ? trigger : base?.querySelector('.hm-space-base-title h1'))?.focus();
    });
    return () => cancelAnimationFrame(frame);
  }, [visible]);
  useEffect(() => {
    const fill = event => {
      if (event.detail.spaceId !== snapshot.identity.spaceId || refused(current.current)) return;
      setQuestion(event.detail.query); setSource(null); setOpen(true);
    };
    const show = event => { if (event.detail.spaceId === snapshot.identity.spaceId && openable(current.current)) setOpen(true); };
    asks.addEventListener('ask', fill);
    asks.addEventListener('open', show);
    return () => { asks.removeEventListener('ask', fill); asks.removeEventListener('open', show); };
  }, [snapshot.identity.spaceId]);
  useEffect(() => {
    if (!triggerable) return undefined;
    const shortcut = event => {
      if (event.key?.toLowerCase() !== 'k' || event.altKey || event.shiftKey || !(MAC ? event.metaKey : event.ctrlKey)) return;
      event.preventDefault(); setOpen(true);
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [triggerable]);
  useEffect(() => {
    if (!open || source) return undefined;
    const frame = requestAnimationFrame(() => input.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [open, source]);

  async function ask(text) {
    const request = questionInput({ query: text, scopes: QUESTION_SCOPES });
    if (!request || busy || !enabled) return;
    const ticket = ++revision.current;
    setQuestion(request.query); setAnswer(null); setSource(null); setBusy(true); setFolding(false);
    setHistory(previous => {
      const next = rememberQuestion(previous, request.query);
      writeHistory(owner, snapshot.identity.spaceId, next);
      return next;
    });
    try {
      const result = await snapshot.act('graphQuestion', request);
      if (ticket === revision.current && !refused(current.current) && result?.status !== 'stale') setAnswer({ ...result, query: request.query });
    } catch {
      if (ticket === revision.current) setAnswer({ status: 'error', query: request.query });
    } finally {
      if (ticket === revision.current) {
        setBusy(false);
        setFolding(!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);
      }
    }
  }
  // Editing the question leaves its answer: the panel goes back to recent and suggested questions.
  const shown = answer && answer.query === question.trim() ? answer : null;
  const recent = recentQuestions(history, question);
  const below = source ? <div className="hm-ask-section" key="source">
      <div><Button variant="ghost" size="sm" onClick={() => setSource(null)}><Icon icon={ArrowLeftIcon} />Back to answer</Button></div>
      <h3 className="hm-ask-source-title">{sourceTitle(source)}</h3>
      <Source source={source} />
    </div>
    : !busy && snapshot.actions.graphQuestion?.pending ? <p key="other-pending" role="status" className="hm-ask-section">Another question is being answered…</p>
    : busy || folding ? <div className={`hm-ask-section hm-ask-searching${folding ? ' is-leaving' : ''}`} key="busy" role="status">
      <AskLoader snapshot={snapshot} /><span>Searching the Memory Vault and Documents…</span>
    </div>
      : shown ? <div className="hm-ask-section" key={`answer:${shown.query}`} aria-live="polite">
        {shown.status === 'ok' ? <Answer receipt={shown} openSource={setSource}
          exploreRelations={() => { setOpen(false); void snapshot.select('memory', 'long').catch(() => {}); }} />
          : shown.status === 'unauthorized' ? <Banner status="warning" title="Graph access unavailable" />
            : shown.status === 'busy' ? <Banner status="warning" title="Answer service is busy">Try again in a moment.</Banner>
              : <Banner status="danger" title="Could not search the graphs">Try again.</Banner>}
      </div>
        : <div key="start">
          {recent.length ? <div className="hm-ask-section hm-ask-recent">
            <p className="hm-ask-label" id="hmAskRecent">Recent</p>
            <ul className="hm-ask-history" aria-labelledby="hmAskRecent">
              {recent.map(text => <li key={text}><Button variant="ghost" className="hm-ask-recent-row" disabled={!enabled}
                onClick={() => { void ask(text); }}><Icon icon={ClockIcon} size="sm" /><span>{text}</span></Button></li>)}
            </ul>
          </div> : null}
          <div className="hm-ask-section">
            <p className="hm-ask-label" id="hmAskSuggestions">Try asking</p>
            <div className="hm-ask-suggestions" role="group" aria-labelledby="hmAskSuggestions">
              {suggestions(snapshot).map(text => <Button key={text} variant="secondary" size="sm" shape="pill" disabled={!enabled}
                onClick={() => { void ask(text); }}>{text}</Button>)}
            </div>
          </div>
        </div>;
  return <>
    {narrow ? null : <div className="hm-space-ask" onClick={event => { if (event.target === event.currentTarget && triggerable) setOpen(true); }}>
      <InputGroup start={<Icon icon={MagnifyingGlassIcon} size="sm" />} end={<span className="hm-space-ask-keys" aria-hidden="true">
        <Kbd>{MAC ? '⌘K' : 'Ctrl K'}</Kbd></span>}>
        <Input size="sm" readOnly value="" placeholder="Ask this space…" aria-label="Ask this space"
          aria-haspopup="dialog" aria-keyshortcuts={MAC ? 'Meta+K' : 'Control+K'} disabled={!triggerable}
          onClick={() => setOpen(true)} onKeyDown={event => {
            if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setOpen(true); }
          }} />
      </InputGroup>
    </div>}
    <Dialog open={visible} onOpenChange={setOpen} presentation="palette" size="lg" title="Ask this space">
      <div className="hm-ask-panel" ref={panel}>
        <form className="hm-ask-form" role="search" aria-label="Ask this space" onSubmit={event => { event.preventDefault(); void ask(question); }}>
          <InputGroup variant="plain" size="lg" start={<Icon icon={MagnifyingGlassIcon} />} end={question && !busy
            ? <Button variant="ghost" size="icon-sm" type="button" aria-label="Clear question"
              onClick={() => { setQuestion(''); input.current?.focus(); }}><Icon icon={XIcon} size="sm" /></Button> : null}>
            <Input ref={input} value={question} maxLength={4000} aria-label="Question" placeholder="Ask this space…"
              enterKeyHint="search" aria-busy={busy} onChange={event => setQuestion(event.target.value)} />
          </InputGroup>
        </form>
        <div className="hm-ask-body"><SmoothHeight><div className="hm-ask-view" key={below.key}>{below}</div></SmoothHeight></div>
        <div className="hm-ask-hints" aria-hidden="true">
          <span><Kbd>↵</Kbd> to ask</span><span><Kbd>Esc</Kbd> to close</span>
        </div>
      </div>
    </Dialog>
  </>;
}
