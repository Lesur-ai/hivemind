// Public consumer contract for the dormant Space composition, #1510.
// No route is registered by this module. SV-SWITCH owns route selection.
import { activityCriteria, activityHash } from './activity-route.js';
// Access (#2122) is shown only when a composition supplies its slot.
export const SPACE_TABS = Object.freeze(['overview', 'memory', 'documents', 'activity', 'access', 'settings']);
export const MEMORY_TIERS = Object.freeze(['short', 'mid', 'long']);
export const READ_STATES = Object.freeze(['idle', 'loading', 'ready', 'empty', 'partial', 'stale', 'error', 'unauthorized']);
// Header data every tab shows (#1512): kept across tab selection, discarded
// with the mount like any other reader; see SpaceReader for when it is read.
export const FRAME_SCOPE = 'frame';
// The header's two graph readers (2026-11-17): the Memory Vault and the Documents graph, one fixed memory each.
export const VAULT_READER = 'graphVault';
export const DOCUMENTS_READER = 'graphDocuments';

/** @typedef {'overview'|'memory'|'documents'|'activity'|'access'|'settings'} SpaceTab */
/** @typedef {{tab: SpaceTab, tier: 'short'|'mid'|'long'|null}} SpaceRoute */
/** @typedef {{view:string, spaceId:string, sessionGeneration:number, epoch:number}} SpaceIdentity */
/** @typedef {{status:string, data:unknown, updatedAt:number|null, error:string|null}} SectionRead */
/**
 * A child reader is activated only for its declared tab; '*' is reserved
 * for explicitly composed common alerts across all tabs. Settings readers
 * therefore never run on initial Overview/Memory/Activity entry. A reader
 * declaring FRAME_SCOPE feeds the shared header instead (graph, LONG count):
 * it must not carry tab-sensitive data. It is read on entry and explicit
 * refresh, never on an automatic cycle, and on a tab switch only while it has
 * no data yet. Reader
 * functions use the supplied call() so all requests inherit space and signal.
 * A '*' reader can declare backgroundIntervalMs to pace automatic attempts
 * and let them settle independently of the main refresh. A tab or '*' reader
 * can instead declare automaticIntervalMs (a number, or route => number where
 * 0 means every cycle) and/or automaticVersion(sections) to be skipped on an
 * automatic cycle until the interval elapsed and the version changed (#2157).
 * Entry, tab switches and explicit refreshes always read it.
 * A FRAME_SCOPE reader can declare held: true (#2717): the answer of its shared read stays available to a tab switch only,
 * which then answers an identical request (same tool and arguments) from it instead of reading again; an explicit refresh
 * or a request with other arguments reads, and a failed read drops the held answer.
 * Return {status:'ok', ...}, {status:'empty'|'partial', ...}, or a typed refusal.
 * @typedef {{tab:SpaceTab|'*'|'frame', when?:(route:SpaceRoute)=>boolean, backgroundIntervalMs?:number,
 *   automaticIntervalMs?:number|((route:SpaceRoute)=>number), automaticVersion?:(sections:object)=>string|null, held?:true, read:(context:{identity:SpaceIdentity,
 *   route:SpaceRoute, signal:AbortSignal, call:Function})=>Promise<object>}} SpaceReader
 */
/**
 * Slots are React nodes or render functions receiving the current snapshot.
 * They are presentation only. Readers/actions are registered separately.
 * @typedef {{graph?:unknown, alerts?:unknown, overview?:unknown,
 *   memory?:unknown, activity?:unknown, access?:unknown, settings?:unknown}} SpaceSlots
 */
/**
 * Actions are explicit user gestures, never effects. run(context, input)
 * receives the same scoped call/signal as readers. allowed(identity) is a
 * presentation guard only: the existing server remains authoritative.
 * @typedef {{allowed?:(identity:object)=>boolean, run:Function}} SpaceAction
 */

export function validSpaceId(value) {
  return typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(value);
}

export function spaceRoute(tab = 'overview', tier, activity, graph = false, shortAgent) {
  if (!SPACE_TABS.includes(tab) || (tier !== undefined && tier !== null && !MEMORY_TIERS.includes(tier))
      || (tab !== 'memory' && tier != null)) throw new TypeError('Invalid Space route');
  if (graph && !(tab === 'documents' || tab === 'memory' && tier === 'long')) throw new TypeError('Invalid graph route');
  return Object.freeze({ tab, tier: tab === 'memory' ? tier || 'short' : null, ...(graph ? { graph: true } : {}),
    ...(tab === 'activity' ? { activity: activityCriteria(activity) } : {}),
    ...(tab === 'memory' && tier === 'short' && shortAgent ? { shortAgent } : {}) });
}

// Compatibility vocabulary only; no business section is mounted here.
export function legacySpaceRoute(spaceId, route) {
  if (!validSpaceId(spaceId)) throw new TypeError('Invalid Space identity');
  const { tab, tier } = spaceRoute(route.tab, route.tier, route.activity);
  if (tab === 'activity') return activityHash(spaceId, route.activity);
  const root = `#/spaces/${encodeURIComponent(spaceId)}`;
  return tab === 'memory' ? `${root}/memory/${tier}`
    : `${root}/${{ overview: 'memory/short', documents: 'documents', activity: 'activity', access: 'access', settings: 'settings' }[tab]}`;
}

export function knownCount(value) {
  return Number.isSafeInteger(value) && value >= 0 ? value : null;
}

/**
 * SHORT/MID come from space_info. LONG (the Memory Vault, MID archives) and
 * Documents are two separate graphs (#1693) and are deliberately not invented
 * there: a child derives `vault` from the archive graph_status and `documents`
 * from the documentary graph_stats.document_count or document_list.total_count.
 * Missing/unreadable values stay null.
 * @typedef {{documents:number|null, vault:number|null}} SpaceHeaderCounts
 * `modules: ['graph']` adds the Space graph module (#1512) from the closed
 * registry: its frame reader and the header graph slot, which has a single
 * owner (a caller graph slot refuses it). It supplies no headerCounts.
 * @typedef {{route?:SpaceRoute, readers?:Object<string,SpaceReader>,
 * actions?:Object<string,SpaceAction>, slots?:SpaceSlots, modules?:string[],
 * headerCounts?:(snapshot:object)=>SpaceHeaderCounts}} SpaceComposition
 */

// Shared facade refusal shapes; readers preserve the original answer.
const denied = new Set(['access_denied', 'unauthorized', 'forbidden', 'read_only', 'not_found']);
// Same facade refusal shapes consumed by the existing Space ontology reader.
export const spaceAccessRefused = result => denied.has(result?.status) || denied.has(result?.reason)
  || denied.has(result?.code)
  || (result?.status === 'error' && typeof result.message === 'string'
    && /^(Access denied to space\b|Authentication required\b)/i.test(result.message));
