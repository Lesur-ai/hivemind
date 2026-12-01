// SHORT reading model for the Space Memory tab, #1515. Pure logic: no React,
// no DOM, no transport of its own. Reads and actions run through the scoped
// call() the Space controller supplies, so every request inherits the space
// and the abort signal of the frame (#1510).
import { MEMORY_TIERS } from './contracts.js';
import { readAgentSpace } from '../browserAccess.js';
import { localAllows, localCaller } from './local-caller.js';

// live_read has no cursor and no offset: the only way to see more notes is a
// larger limit, and the server bounds it (MAX_LIVE_READ_LIMIT). The view
// therefore pages by raising the limit one step at a time up to that bound and
// then says plainly that older notes are out of reach.
export const SHORT_PAGE = 100;
export const SHORT_CAP = 500;

export const NOTE_COLUMNS = Object.freeze([
  Object.freeze({ key: 'content', label: 'Note', locked: true }),
  Object.freeze({ key: 'category', label: 'Category', sort: 'category' }),
  Object.freeze({ key: 'tags', label: 'Tags' }),
  Object.freeze({ key: 'agent', label: 'Agent', sort: 'agent' }),
  Object.freeze({ key: 'time', label: 'Received', sort: 'time' }),
]);
export const DEFAULT_COLUMNS = Object.freeze(NOTE_COLUMNS.map(column => column.key));
export const CATEGORY_COLOR = Object.freeze({ decision: 'purple', todo: 'blue', issue: 'red', question: 'yellow', insight: 'teal', progress: 'green', observation: 'gray' });
export const DATE_OPTIONS = Object.freeze([
  { value: 'today', label: 'Last 24 hours' }, { value: 'week', label: 'Last 7 days' },
  { value: 'month', label: 'Last 30 days' }, { value: 'older', label: 'Older' },
]);

const DAY = 86400000;
const str = value => typeof value === 'string' ? value : '';

/** One note as the view uses it. Anything that is not a plain note is refused. */
export function cleanNote(raw, index = 0) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const filename = str(raw.filename);
  return Object.freeze({
    // filename is the stable identity of a note; position is only a last resort
    // so a malformed row still renders exactly once.
    key: filename || `note-${index}`,
    filename,
    noteId: str(raw.note_id),
    agent: str(raw.agent),
    // The author's identity (#2157): an agent-scoped consolidation is keyed by it, not by the displayed label.
    agentId: str(raw.agent_id),
    localActorId: str(raw.local_actor_id),
    category: str(raw.category),
    tags: Object.freeze(Array.isArray(raw.tags) ? raw.tags.filter(tag => typeof tag === 'string' && tag) : []),
    timestamp: str(raw.timestamp),
    content: str(raw.content),
  });
}

/** Bucket of a note's age. An unreadable timestamp is its own bucket. */
export function noteAge(note, now) {
  const at = Date.parse(note.timestamp);
  if (Number.isNaN(at)) return 'unknown';
  const age = now - at;
  return age < DAY ? 'today' : age < 7 * DAY ? 'week' : age < 30 * DAY ? 'month' : 'older';
}

/** Option values of one note for a FilterBar field. "Last 7 days" includes today. */
export function noteValues(note, field, now) {
  if (field === 'agent') return note.agent ? [note.agent] : [];
  if (field === 'category') return note.category ? [note.category] : [];
  if (field === 'tag') return [...note.tags];
  if (field === 'date') {
    const age = noteAge(note, now);
    return { today: ['today', 'week', 'month'], week: ['week', 'month'], month: ['month'], older: ['older'] }[age] || [];
  }
  return [];
}

export function matchesQuery(note, query) {
  const needle = query.trim().toLowerCase();
  return !needle || `${note.content}\n${note.agent}\n${note.category}\n${note.tags.join(' ')}`.toLowerCase().includes(needle);
}

const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
/**
 * Stable order: the chosen key, then newest first, then filename, so two reads
 * of the same notes always list them identically (no flicker on refresh).
 */
export function sortNotes(notes, sort) {
  const direction = sort.order === 'asc' ? 1 : -1;
  const value = note => sort.key === 'time' ? note.timestamp : sort.key === 'category' ? note.category : sort.key === 'agent' ? note.agent : note.timestamp;
  return [...notes].sort((a, b) => direction * compare(value(a), value(b)) || compare(b.timestamp, a.timestamp) || compare(a.key, b.key));
}

export function filterFields(notes) {
  const unique = values => [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b));
  return {
    agent: unique(notes.map(note => note.agent)),
    category: unique(notes.map(note => note.category)),
    tag: unique(notes.flatMap(note => note.tags)),
  };
}

/**
 * What the table is allowed to claim about its rows. `complete` is true only
 * when the server said nothing is left (has_more false): then, and only then,
 * a filter or sort result is the answer for the whole space.
 */
export function coverage({ loaded, shown, hasMore, limit, filtered, serverTotal }) {
  const capped = hasMore && limit >= SHORT_CAP;
  const complete = !hasMore;
  const total = Number.isSafeInteger(serverTotal) && serverTotal >= loaded ? serverTotal : null;
  const noun = count => `${count} ${count === 1 ? 'note' : 'notes'}`;
  let text;
  // Everything loaded and nothing filtered needs no status (#1943 design review).
  if (complete) text = filtered && loaded > 0 ? `${shown} of ${noun(loaded)}` : '';
  else if (filtered && loaded === 0) text = '0 loaded notes match';
  else {
    const of = total !== null ? ` of ${total}` : '+';
    text = filtered ? `${shown} of the newest ${loaded} loaded notes` : `Newest ${loaded}${of} loaded`;
  }
  const note = complete ? ''
    : capped ? `Only the newest ${SHORT_CAP} notes can be loaded here; older notes are not reachable in this view. Search, filters and sort apply to the loaded notes only.`
      : 'More notes exist on the server. Search, filters and sort apply to the loaded notes only.';
  return Object.freeze({ complete, capped, text, note, canLoadMore: hasMore && limit < SHORT_CAP });
}

// The time of the oldest note of a read: live_read returns the newest notes, so a cut read covers SHORT down to it.
const oldestOf = notes => notes.reduce((oldest, note) => {
  const at = Date.parse(note.timestamp);
  return Number.isFinite(at) && at < oldest ? at : oldest;
}, Infinity);
/**
 * Whether a later read covers a note's place in SHORT (#2176). A read that was not cut (has_more false) covers
 * everything; a cut one covers only notes newer than its oldest note. A note at or past that edge may only have
 * moved beyond the read's limit, or have been out of reach before: its presence or absence proves nothing.
 */
export function readCovers(read, note) {
  if (!read?.notes) return false;
  if (!read.hasMore) return true;
  const at = Date.parse(note.timestamp);
  return Number.isFinite(at) && at > oldestOf(read.notes);
}

/** Notes of an earlier read that a later read proves are gone from SHORT (#2176). */
export function departedNotes(before, after) {
  if (!before?.notes || !after?.notes) return [];
  const present = new Set(after.notes.map(note => note.key));
  return before.notes.filter(note => !present.has(note.key) && readCovers(after, note));
}

/** Next page size, never past the server bound and never down. */
export function nextLimit(limit) {
  return Math.min(SHORT_CAP, Math.max(SHORT_PAGE, Number.isSafeInteger(limit) ? limit : SHORT_PAGE) + SHORT_PAGE);
}

/** Tiny observable state. One store per Space mount; React reads it with useSyncExternalStore. */
export function createShortStore() {
  let state = Object.freeze({
    limit: SHORT_PAGE, query: '', conditions: Object.freeze([]), sort: Object.freeze({ key: 'time', order: 'desc' }),
    columns: DEFAULT_COLUMNS, open: null, openScope: null, scope: null, more: false, offsets: [0],
  });
  const listeners = new Set();
  return Object.freeze({
    get: () => state,
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    set(patch) {
      state = Object.freeze({ ...state, ...patch });
      for (const listener of [...listeners]) listener();
    },
  });
}

/** The SHORT reader. Active only on the short tier, so MID/LONG never trigger a live_read. */
export function createShortReader(store) {
  return Object.freeze({
    tab: 'memory',
    async read(context) {
      if (context.route.tier !== 'short') return { status: 'empty', notes: [], hasMore: false, limit: 0 };
      const { shortAgent } = context.route;
      const scope = shortAgent || null;
      if (scope !== store.get().scope) store.set({ scope, open: null, query: '', conditions: [], limit: SHORT_PAGE, offsets: [0] });
      const { limit, offsets } = store.get();
      const offset = offsets.at(-1);
      let result;
      try {
        result = shortAgent ? await readAgentSpace(context.identity.spaceId, shortAgent, limit, context.signal, offset)
          : await context.call('live_read', { limit });
      } catch (error) {
        if (shortAgent && error.status === 403) return { status: 'unauthorized' };
        throw error;
      }
      if (result?.status !== 'ok' || !Array.isArray(result.notes)) {
        // A typed refusal keeps its shape so the controller can tell it from an error.
        return result && typeof result === 'object' && typeof result.status === 'string' && result.status !== 'ok'
          ? result : { status: 'error', message: 'Unexpected live_read response' };
      }
      const seen = new Set();
      const notes = [];
      result.notes.forEach((raw, index) => {
        const note = cleanNote(raw, index);
        if (!note || seen.has(note.key)) return;
        seen.add(note.key);
        notes.push(note);
      });
      const hasMore = result.has_more === true;
      return { status: hasMore ? 'partial' : notes.length ? 'ok' : 'empty', notes, hasMore, limit,
        ...(shortAgent ? { matchingTotal: result.matching_total, agentName: result.agent_name, offset,
          nextOffset: Number.isSafeInteger(result.next_offset) && result.next_offset > offset ? result.next_offset : null } : {}) };
    },
  });
}

const HIERARCHY = ['read', 'write', 'manage', 'admin'];
/** Presentation guard only; bank_consolidate stays authoritative on the server. */
export function consolidationRights(identity) {
  // #2915: a local caller consolidates its own notes or every agent's (profile L, local-caller.js).
  if (localCaller(identity)) {
    const allowed = localAllows(identity, 'mid_consolidate');
    const agent = typeof identity.client_name === 'string' ? identity.client_name.trim() : '';
    return Object.freeze({ write: allowed, manage: allowed, agent });
  }
  const permissions = Array.isArray(identity?.permissions) ? identity.permissions : [];
  const rank = Math.max(-1, ...permissions.map(permission => HIERARCHY.indexOf(permission)));
  const browser = identity?.auth_mode === 'browser';
  const agent = !browser && typeof identity?.client_name === 'string' ? identity.client_name.trim() : '';
  return Object.freeze({ write: rank >= (browser ? 2 : 1), manage: rank >= 2, agent, ...(browser ? { browser: true } : {}) });
}

export const CONSOLIDATION_SCOPES = Object.freeze(['mine', 'all']);

/**
 * Toolbar consolidation control (#1943 SH-2). A count is named only when it is
 * the count of the scope the action will use: a browser session can only
 * consolidate every agent's notes, and the space's waiting total is that scope.
 * A known zero reads "Nothing to consolidate" and disables the action, as in
 * the reference. An agent session starts on its own notes, whose count is not
 * known here, so it is never labelled with (or disabled by) the all-agent total.
 */
export function consolidateControl(rights, waiting) {
  if (!rights?.browser || !rights.write || !Number.isSafeInteger(waiting) || waiting < 0) {
    return Object.freeze({ label: 'Consolidate', nothing: false });
  }
  return Object.freeze(waiting === 0 ? { label: 'Nothing to consolidate', nothing: true }
    : { label: `Consolidate ${waiting} ${waiting === 1 ? 'note' : 'notes'}`, nothing: false });
}

/**
 * One-line table preview of a note (#1943 SH-3), as in the reference: line
 * breaks read " · " and a "- " list marker that starts a line is dropped. The
 * note itself, its reader and its search text are unchanged.
 */
export function notePreview(content) {
  return content.replace(/\s*\n+\s*/g, ' · ').replace(/ · - /g, ' · ');
}

/**
 * Same request the Portal launcher sends: bank_consolidate with the caller's
 * agent for "mine" and an empty agent for "all". The scope is always explicit
 * and never derived from what the table shows.
 */
export function consolidationAction(identity) {
  return Object.freeze({
    allowed: caller => consolidationRights(caller).write,
    async run(context, input) {
      const scope = input?.scope;
      const rights = consolidationRights(identity());
      if (!CONSOLIDATION_SCOPES.includes(scope) || !rights.write || (scope === 'all' && !rights.manage) || (scope === 'mine' && !rights.agent)) {
        return { status: 'refused', message: 'Choose notes you have permission to consolidate.' };
      }
      const result = await context.call('bank_consolidate', { agent: scope === 'all' ? '' : rights.agent });
      return ['running', 'queued'].includes(result?.status) ? result
        : { status: 'error', message: typeof result?.message === 'string' && result.message
          ? result.message : 'The outcome is unknown; check the jobs before trying again.' };
    },
  });
}

/** Segment values are exactly the frame's tiers; a segment never invents a route. */
export const TIER_SEGMENTS = Object.freeze(MEMORY_TIERS.map(tier => Object.freeze({
  value: tier, label: { short: 'Short', mid: 'Mid', long: 'Long' }[tier],
  name: { short: 'Short · Live notes', mid: 'Mid · Memory Bank', long: 'Long · Memory Vault' }[tier],
})));
