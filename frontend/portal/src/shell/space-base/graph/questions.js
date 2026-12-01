import { spaceAccessRefused as refused } from '../contracts.js';
import { VAULT_READER, graphState, graphView } from './model.js';

export const QUESTION_SCOPES = Object.freeze(['mid_archive', 'document']);
export const scopeName = scope => scope === 'mid_archive' ? 'Memory' : 'Documents';
const boundedText = (value, max) => typeof value === 'string'
  && (value.length <= max || [...value].length <= max);

export function questionInput(input) {
  const query = typeof input?.query === 'string' ? input.query.trim() : '';
  const scopes = input?.scopes;
  if (!query || query.length > 4000 || !Array.isArray(scopes) || !scopes.length || scopes.length > 2
      || new Set(scopes).size !== scopes.length || scopes.some(scope => !QUESTION_SCOPES.includes(scope))) return null;
  return { query, scopes: QUESTION_SCOPES.filter(scope => scopes.includes(scope)) };
}

export function questionAnswer(data, scopes, spaceId) {
  const { answer, sources, corpora } = data ?? {};
  if (data?.status !== 'ok' || data.space_id !== spaceId
      || !Array.isArray(corpora) || corpora.length !== scopes.length
      || !corpora.every((item, index) => item?.scope === scopes[index]
        && ['ok', 'empty', 'unavailable'].includes(item.status))
      || !Array.isArray(sources)
      || !sources.every((source, index) => source?.number === index + 1
        && corpora.some(item => item.scope === source.scope && item.status === 'ok')
        // The server keeps LONG's source context and temporal annotations with each passage (#2140).
        && typeof source.passage === 'string'
        && ['filename', 'path', 'capturedAt', 'ingestedAt'].every(key => typeof source[key] === 'string'))) return null;
  if (answer?.status === 'ok') {
    if (!boundedText(answer.text, 4000) || !answer.text.trim()
        || !Array.isArray(answer.citations) || !answer.citations.length
        || !answer.citations.every(number => Number.isInteger(number) && number > 0 && number <= sources.length)
        || new Set(answer.citations).size !== answer.citations.length) return null;
  } else if (!['insufficient', 'unavailable'].includes(answer?.status)) {
    return null;
  }
  const answerGraph = answer.status === 'ok' && scopes.length === 1
    ? graphView({ graph_view: data.answer_graph }) : null;
  return { status: 'ok', answer, sources, corpora, ...(answerGraph?.nodes.length ? { answerGraph } : {}) };
}

export async function askGraphs(context, input) {
  const request = questionInput(input);
  // A question is asked of the whole space from the header, on every tab (#2701): no route gate.
  if (!request || !context.isCurrent()) return { status: 'invalid' };
  try {
    const data = await context.call('long_query', { query: request.query, answer_scopes: request.scopes });
    if (!context.isCurrent()) return { status: 'stale' };
    if (refused(data)) return { status: 'unauthorized' };
    if (data?.status === 'busy') return { status: 'busy' };
    return questionAnswer(data, request.scopes, context.identity.spaceId) ?? { status: 'error' };
  } catch {
    return { status: context.isCurrent() ? 'error' : 'stale' };
  }
}

// The header question's pure parts (#2701), apart from SpaceAsk.jsx so the runtime suite can witness them.
const GENERIC = ['What changed recently?', 'Which decisions were made?', 'What is still open?'];

/** Questions worth asking: three general ones, then the two most mentioned people, teams or systems of the Vault. */
const NAMED = /person|people|team|system|service|project|product|organi[sz]ation|technology|tool/i;
const askAbout = node => /person|people/i.test(node.type) ? `What is ${node.label} working on?`
  : /team/i.test(node.type) ? `What does ${node.label} own?` : `What do we know about ${node.label}?`;
export function suggestions(snapshot) {
  const state = graphState(snapshot.sections[VAULT_READER], snapshot.sections.metadata);
  if (state.kind !== 'ready') return GENERIC;
  const mentions = node => Number.isFinite(node.mentions) ? node.mentions : 0;
  const concepts = state.view.nodes
    .filter(node => node.node_type !== 'document' && typeof node.label === 'string' && node.label.trim() && node.label.length <= 40)
    .map(node => ({ ...node, label: node.label.trim(), type: typeof node.type === 'string' ? node.type : '' }))
    .sort((a, b) => (NAMED.test(b.type) - NAMED.test(a.type)) || mentions(b) - mentions(a))
    .slice(0, 2).map(askAbout);
  return [...GENERIC, ...concepts];
}

// The last ten questions of this space, kept for this browser tab only (sessionStorage): a question can carry
// sensitive context, so it does not outlive the tab. Each list names its owner, the signed-in user and tenant or
// the token, and is read back by that owner only; sign-out, a new owner and lost access remove it.
const HISTORY = 10;
const PREFIX = 'hm-space-ask-history:';
export const historyKey = spaceId => `${PREFIX}${spaceId}`;
export function historyOwner(identity) {
  if (identity?.auth_mode === 'browser') return typeof identity.user_id === 'string' && identity.user_id
    ? JSON.stringify(['user', identity.tenant_id ?? null, identity.user_id]) : null;
  return typeof identity?.client_name === 'string' && identity.client_name
    ? JSON.stringify(['token', identity.client_name]) : null;
}
export function readHistory(owner, spaceId) {
  if (!owner) return [];
  try {
    const held = JSON.parse(sessionStorage.getItem(historyKey(spaceId)) || 'null');
    if (held?.owner !== owner || !Array.isArray(held.list)) return [];
    return held.list.filter(item => typeof item === 'string').slice(0, HISTORY);
  } catch { return []; }
}
export function writeHistory(owner, spaceId, list) {
  if (!owner) return;
  try { sessionStorage.setItem(historyKey(spaceId), JSON.stringify({ owner, list })); } catch { /* the list still lives in memory */ }
}
export function forgetHistory(spaceId) {
  try { sessionStorage.removeItem(historyKey(spaceId)); } catch { /* optional */ }
}
/** Removes every space's list, except those of `owner` when one is named. */
export function clearQuestionHistory(owner = null) {
  try {
    const keys = Array.from({ length: sessionStorage.length }, (_, index) => sessionStorage.key(index))
      .filter(key => key?.startsWith(PREFIX));
    for (const key of keys) {
      let held = null;
      try { held = JSON.parse(sessionStorage.getItem(key)); } catch { /* unreadable: removed */ }
      if (!owner || held?.owner !== owner) sessionStorage.removeItem(key);
    }
  } catch { /* Private browsing may disable storage. */ }
}
export const rememberQuestion = (list, query) => [query, ...list.filter(item => item !== query)].slice(0, HISTORY);
export function recentQuestions(list, question) {
  const typed = question.trim().toLowerCase();
  return list.filter(item => !typed || item.toLowerCase().includes(typed));
}
