import { FRAME_SCOPE, SPACE_TABS, spaceRoute, validSpaceId, spaceAccessRefused as refused } from './contracts.js';

const idle = () => Object.freeze({ status: 'idle', data: null, updatedAt: null, error: null });
const owns = (object, key) => Object.hasOwn(object, key);

// Answers a reader publishes while its read is still running, scoped to one refresh. The header graph decides its
// memory from one such answer (the documentary status) instead of waiting for the whole Overview read.
function signalBag(reuse = false) {
  const values = new Map(), waiters = new Map();
  // `reuse`: this pass is a tab switch, which may answer a header read from what the frame already holds (#2717).
  return { values, reads: new Map(), reuse,
    set(name, value) {
      if (values.has(name)) return;
      values.set(name, value);
      waiters.get(name)?.forEach(resolve => resolve());
      waiters.delete(name);
    },
    wait: name => values.has(name) ? Promise.resolve() : new Promise(resolve => waiters.set(name, [...(waiters.get(name) || []), resolve])) };
}

/**
 * One frame per existing host route mount. The host owns session/epoch and
 * disposal; this controller owns only read revisions and child composition.
 * @param {{mount:object, spaceId:string, route?:object, callTool:Function,
 * publish:Function, breadcrumb:Function, readers?:Object<string,import('./contracts.js').SpaceReader>,
 * actions?:Object<string,import('./contracts.js').SpaceAction>, identity:Function}} options
 */
export function createSpaceController(options) {
  const { mount, spaceId, callTool, publish, breadcrumb, identity: callerIdentity,
    readers = {}, actions = {} } = options;
  if (!validSpaceId(spaceId) || mount.spaceId !== spaceId || !mount.isCurrent()
      || typeof callTool !== 'function' || typeof callerIdentity !== 'function') {
    throw new TypeError('Invalid Space mount');
  }
  for (const [name, reader] of Object.entries(readers)) {
    if (name === 'metadata' || !(SPACE_TABS.includes(reader?.tab) || reader?.tab === '*' || reader?.tab === FRAME_SCOPE)
        || typeof reader.read !== 'function' || (reader.when !== undefined && typeof reader.when !== 'function')
        || (reader.backgroundIntervalMs !== undefined
          && (reader.tab !== '*' || !Number.isSafeInteger(reader.backgroundIntervalMs) || reader.backgroundIntervalMs <= 0))
        || (reader.automaticIntervalMs !== undefined && (reader.tab === FRAME_SCOPE || reader.backgroundIntervalMs !== undefined
          || !(typeof reader.automaticIntervalMs === 'function' || Number.isSafeInteger(reader.automaticIntervalMs) && reader.automaticIntervalMs > 0)))
        || (reader.automaticVersion !== undefined && (reader.tab === FRAME_SCOPE || typeof reader.automaticVersion !== 'function'))
        || (reader.held !== undefined && (reader.held !== true || reader.tab !== FRAME_SCOPE))
        || (reader.select !== undefined && (typeof reader.select !== 'function' || reader.tab !== 'activity'))
        || (reader.source !== undefined && (typeof reader.source !== 'function' || typeof reader.auto !== 'function'
          || reader.tab !== FRAME_SCOPE))) {
      throw new TypeError('Invalid Space reader');
    }
  }
  for (const action of Object.values(actions)) {
    if (typeof action?.run !== 'function' || (action.allowed && typeof action.allowed !== 'function')) {
      throw new TypeError('Invalid Space action');
    }
  }
  const identity = Object.freeze({ view: mount.view, spaceId,
    sessionGeneration: mount.sessionGeneration, epoch: mount.epoch });
  let route = spaceRoute(options.route?.tab, options.route?.tier, options.route?.activity, options.route?.graph, options.route?.shortAgent);
  // Which memory the header graph reads (#1693): the route and, on the other tabs, the
  // documentary status decide it through the graph reader's `source`/`auto` policy.
  // There is no user-facing selector; the boolean only addresses the existing `archive` argument.
  let graphArchive = route.tab === 'memory' && route.tier === 'long';
  // Answers readers published before their read completed (see signalBag). Display consumers read them through the
  // snapshot, so nothing that depends on the same observation lags behind the graph that already used it.
  let observed = Object.freeze({});
  let disposed = false;
  let revision = 0;
  let refreshFlight = null;
  const flights = new Map();
  const backgroundAttempts = new Map();
  // Paced readers (#2157): when each last started and which version it last read, per mount.
  const pacedAttempts = new Map(), pacedVersions = new Map();
  // Answers the header's `held` frame readers last got, by request signature (#2717). Only a tab switch reads from it, and
  // only an identical request (same tool and arguments): an explicit refresh, a change of arguments or a new mount
  // (a new controller) reads again, and a read that failed drops its entry so a stale answer is never passed off as current.
  const heldReads = new Map();
  const holds = key => owns(readers, key) && readers[key].held === true;
  const pendingActions = new Map();
  const sections = Object.create(null);
  // Frame readers outlive tab selection but never the mount or identity.
  const framed = key => key === 'metadata' || owns(readers, key) && readers[key].tab === FRAME_SCOPE;
  sections.metadata = idle();
  for (const key of Object.keys(readers)) sections[key] = idle();
  const current = () => !disposed && mount.isCurrent() && mount.container.isConnected
    && mount.spaceId === identity.spaceId && mount.epoch === identity.epoch
    && mount.sessionGeneration === identity.sessionGeneration;
  const snapshot = () => Object.freeze({ identity, route, graphArchive, observed, sections: Object.freeze({ ...sections }),
    busy: flights.size > 0, actions: Object.freeze(Object.fromEntries(Object.entries(actions).map(([key, value]) =>
      // `pending`: this action's own run is in flight. It is not enabled again, but its caller may still offer a way back to it
      // (#2772: the Ask palette's trigger stays focusable while its question is answered).
      [key, { enabled: current() && !pendingActions.has(key) && (!value.allowed || value.allowed(callerIdentity()) === true),
        pending: pendingActions.has(key) }]))),
    refresh, select, act });
  function emit() {
    if (current()) publish(snapshot());
  }
  function crumbs() {
    if (current()) breadcrumb({ identity, label: sections.metadata.data?.display_name || spaceId });
  }
  function context(controller, expectedRevision, automatic = false, frame = false, signals = null, held = false) {
    const active = () => current() && (frame || revision === expectedRevision) && !controller.signal.aborted;
    return Object.freeze({ identity, route, graphArchive, signal: controller.signal, automatic,
      // A stale reader can neither publish nor decide anything.
      publish(name, value) {
        if (!active()) return;
        observed = Object.freeze({ ...observed, [name]: value });
        signals?.set(name, value);
        emit();
      },
      // The status tool is job-keyed and accepts no space_id. Enforce the
      // returned space before exposing its data to this Space composition.
      async readConsolidation(jobId) {
        if (!active() || typeof jobId !== 'string' || !jobId) throw new Error('Stale Space request');
        const result = await callTool('bank_consolidation_status', { job_id: jobId }, { signal: controller.signal });
        if (!active()) throw new Error('Stale Space response');
        return result?.space_id === spaceId && result.job_id === jobId ? result : { status: 'not_found' };
      },
      call(tool, args = {}) {
        if (!active()) return Promise.reject(new Error('Stale Space request'));
        // Child code cannot accidentally send a request for another space.
        if (owns(args, 'space_id') && args.space_id !== spaceId) return Promise.reject(new Error('Space scope mismatch'));
        // The analytics facade takes a plural filter, not space_id. Never
        // permit this single-space composition to widen that scope.
        const plural = tool === 'space_activity_summary' || tool === 'space_activity_operations';
        if (plural && owns(args, 'space_ids') && args.space_ids !== spaceId) {
          return Promise.reject(new Error('Space scope mismatch'));
        }
        const scoped = plural ? { ...args, space_ids: spaceId } : { ...args, space_id: spaceId };
        // Only identical observation reads in this refresh share transport.
        // No result survives the refresh and effects never enter this map.
        const shared = signals?.reads && ['space_info', 'graph_status', 'long_pending_list'].includes(tool);
        const key = shared ? JSON.stringify([tool, scoped]) : null;
        let request = shared && signals.reads.get(key);
        if (!request && shared && held && signals.reuse && heldReads.has(key)) {
          request = Promise.resolve(heldReads.get(key));
          signals.reads.set(key, request);
        }
        if (!request) {
          request = callTool(tool, scoped, { signal: controller.signal });
          if (shared) signals.reads.set(key, request);
        }
        return request
          .then(result => {
            if (!active()) throw new Error('Stale Space response');
            if (shared && held) {
              if (['ok', 'empty', 'partial'].includes(result?.status)) heldReads.set(key, result); else heldReads.delete(key);
            }
            return result;
          }, error => {
            if (shared && held) heldReads.delete(key);
            throw error;
          });
      },
      // Tools keyed by a space-prefixed resource (backup_id) take no space_id:
      // the console facade passes arguments verbatim to the tool signature.
      callResource(tool, field, id, args = {}) {
        if (!active()) return Promise.reject(new Error('Stale Space request'));
        if (typeof field !== 'string' || !field || owns(args, field) || owns(args, 'space_id')
            || typeof id !== 'string' || !id.startsWith(`${spaceId}/`) || id.length <= spaceId.length + 1) {
          return Promise.reject(new Error('Space scope mismatch'));
        }
        return callTool(tool, { ...args, [field]: id }, { signal: controller.signal })
          .then(result => {
            if (!active()) throw new Error('Stale Space response');
            return result;
          });
      }, isCurrent: active,
      // Same mount and session, whatever the tab: a dispatched destructive
      // request keeps mattering after a tab change aborts its transport.
      isMounted: current });
  }
  async function readSection(key, reader, expectedRevision, automatic, signals = null) {
    if (!current()) return;
    // An explicit refresh can replace a targeted inspector read in the same
    // revision. Fence its reader continuation as well as its publication.
    flights.get(key)?.abort();
    const controller = new AbortController();
    flights.set(key, controller);
    const previous = sections[key];
    // A retry after a failed read keeps the old data marked as unconfirmed until a read is answered, whatever the view
    // that is mounted meanwhile (#2178): a reloading section is not proof that its data is current again.
    const unconfirmed = ['stale', 'error'].includes(previous.status) || previous.unconfirmed === true;
    sections[key] = Object.freeze({ ...previous, status: 'loading', error: null, ...(unconfirmed ? { unconfirmed: true } : {}) });
    emit();
    try {
      const ctx = context(controller, expectedRevision, automatic, framed(key), signals, holds(key));
      const result = await reader(ctx);
      if (!ctx.isCurrent() || flights.get(key) !== controller) return;
      if (key === 'metadata' && result?.space_id !== undefined && result.space_id !== spaceId) {
        throw new Error('Space identity mismatch');
      }
      if (!result || !['ok', 'empty', 'partial'].includes(result.status)) {
        const unauthorized = refused(result);
        sections[key] = Object.freeze({ status: unauthorized ? 'unauthorized' : previous.data ? 'stale' : 'error',
          data: unauthorized ? null : previous.data, updatedAt: unauthorized ? null : previous.updatedAt,
          error: unauthorized ? 'Access unavailable' : 'Could not read this section' });
      } else {
        sections[key] = Object.freeze({ status: result.status === 'ok' ? 'ready' : result.status,
          data: result, updatedAt: Date.now(), error: null });
      }
    } catch {
      if (!current() || (!framed(key) && revision !== expectedRevision) || controller.signal.aborted) return;
      sections[key] = Object.freeze({ ...previous, status: previous.data ? 'stale' : 'error', error: 'Could not read this section' });
    } finally {
      if (flights.get(key) === controller) {
        flights.delete(key);
        if (key === 'metadata' && previous.data?.display_name !== sections.metadata.data?.display_name) crumbs();
      }
      emit();
    }
  }
  function cancelReads(keepFrame = false) {
    for (const [key, controller] of flights) {
      if (keepFrame && framed(key)) continue;
      controller.abort();
      flights.delete(key);
    }
    refreshFlight = null;
  }
  // 'archive' | 'documents' for a route that fixes the graph, else null while the choice depends
  // on the documentary status the Overview reads. Only a frame reader declaring a policy has one.
  function fixedSource(reader) {
    const source = reader.source({ route });
    return source === 'archive' ? true : source === 'documents' ? false : null;
  }
  // Point the header graph at another memory: the old read is fenced and its data withdrawn at once.
  function useGraphSource(key, archive) {
    if (archive === graphArchive) return false;
    flights.get(key)?.abort();
    flights.delete(key);
    graphArchive = archive;
    sections[key] = idle();
    return true;
  }
  // A paced reader is skipped on an automatic cycle while its interval has not elapsed or, with a version, while
  // the version it last read is still current. Entry, a tab switch and an explicit refresh always read it.
  function paced(key, reader, automatic) {
    const interval = typeof reader.automaticIntervalMs === 'function' ? reader.automaticIntervalMs(route) : reader.automaticIntervalMs;
    const version = reader.automaticVersion ? reader.automaticVersion(sections) ?? null : undefined;
    const now = performance.now(), last = pacedAttempts.get(key);
    // A read made before its version was known (the entry read, beside the first space_info) stands for the first
    // version seen next: it is not read again for that.
    if (version !== undefined && version !== null && last !== undefined && pacedVersions.get(key) === null) pacedVersions.set(key, version);
    const elapsed = !(Number.isFinite(interval) && interval > 0) || now - last >= interval;
    // A failed read is retried at its interval even when nothing it depends on changed.
    const changed = version === undefined || version !== pacedVersions.get(key) || ['stale', 'error'].includes(sections[key].status);
    // A reader that never answered is paced too: a failing entry read retries at its interval, not on every tick.
    const due = !automatic || last === undefined || elapsed && changed;
    if (!due) return false;
    if (interval !== undefined || version !== undefined) {
      pacedAttempts.set(key, now);
      if (version !== undefined) pacedVersions.set(key, version);
    }
    return true;
  }
  function refresh(options = {}) {
    if (!current()) return Promise.resolve({ skipped: true });
    if (refreshFlight) return refreshFlight;
    if (options.section === 'activity' && route.tab === 'activity' && readers.activity?.select && sections.activity.data) {
      const ticket = revision, signals = signalBag();
      return Promise.all([
        readSection('metadata', ctx => ctx.call('space_info'), ticket, false, signals),
        readSection('activity', ctx => readers.activity.select(ctx, sections.activity.data, { refresh: true }), ticket, true, signals),
      ]);
    }
    const ticket = revision;
    const started = new Map();
    const signals = signalBag(options.frame === false);
    const work = [readSection('metadata', ctx => ctx.call('space_info'), ticket, options.automatic === true, signals)];
    let sourced = null;
    for (const [key, reader] of Object.entries(readers)) {
      if (reader.source) { sourced = [key, reader]; continue; }
      if ((reader.tab === '*' || reader.tab === route.tab) && (!reader.when || reader.when(route))) {
        if (reader.backgroundIntervalMs) {
          // Slow observations share the mount's fencing, but never hold up the feed.
          const now = performance.now(), last = backgroundAttempts.get(key);
          if (!flights.has(key) && (!options.automatic || last === undefined || now - last >= reader.backgroundIntervalMs)) {
            backgroundAttempts.set(key, now);
            void readSection(key, reader.read, ticket, options.automatic === true);
          }
          continue;
        }
        if (!paced(key, reader, options.automatic === true)) continue;
        const flight = readSection(key, reader.read, ticket, options.automatic === true, signals);
        started.set(key, flight); work.push(flight);
      }
      // Frame (header) reads run on entry and explicit refresh only: never on
      // an automatic cycle, and on a tab switch only while they have no data.
      // A frame read still in flight across a tab switch publishes by itself. Frame reads join this refresh's
      // shared reads, so the header's two graphs and the policy graph read cost one call per memory.
      else if (reader.tab === FRAME_SCOPE && !flights.has(key) && options.automatic !== true
          && (options.frame !== false || !sections[key].data)) work.push(readSection(key, reader.read, ticket, false, signals));
    }
    if (sourced && options.automatic !== true) {
      const [key, reader] = sourced;
      work.push((async () => {
        let archive = fixedSource(reader);
        if (archive === null) {
          // One answer decides it: the documentary status of this very refresh, as soon as that read answers
          // (not when the unrelated reads of the same pass finish). The graph itself is then read once, for
          // the memory chosen; there is no probe of either memory.
          await Promise.race([signals.wait('documentary'), started.get('overviewAlerts')]);
          if (!current() || revision !== ticket) return;
          archive = reader.auto({ sections, early: signals.values }) ?? true;
        }
        const changed = useGraphSource(key, archive);
        if (!flights.has(key) && (options.frame !== false || changed || !sections[key].data)) {
          await readSection(key, reader.read, ticket, false, signals);
        }
      })());
    }
    const flight = Promise.all(work).then(() => {
      if (!current() || revision !== ticket) return { skipped: true };
      const failed = Object.keys(sections).filter(key => ['error', 'stale', 'unauthorized'].includes(sections[key].status));
      // The failed sections ride on the error: a live poller counts only the reads it depends on.
      if (failed.length) throw Object.assign(new Error('Space refresh failed'), { failed });
      return { follow: true };
    }).finally(() => { if (refreshFlight === flight) refreshFlight = null; });
    refreshFlight = flight;
    return flight;
  }
  function select(tab, tier, activity, navigation, graph = false, shortAgent) {
    if (!current()) return Promise.resolve({ skipped: true });
    const next = spaceRoute(tab, tier, activity, graph, shortAgent);
    if (JSON.stringify(next) === JSON.stringify(route)) return Promise.resolve({ skipped: true });
    if (next.tab === route.tab && next.tier === route.tier && next.shortAgent === route.shortAgent
        && JSON.stringify(next.activity) === JSON.stringify(route.activity)) {
      route = next;
      options.onSelect?.(next, navigation);
      emit();
      return Promise.resolve({ follow: true });
    }
    const activityOnly = !refreshFlight && route.tab === 'activity' && next.tab === 'activity' && readers.activity?.select
      && sections.activity.data && ['ready', 'partial', 'loading'].includes(sections.activity.status)
      && sections.metadata.data && ['ready', 'loading'].includes(sections.metadata.status);
    revision += 1;
    cancelReads(true);
    for (const controller of pendingActions.values()) controller.abort();
    pendingActions.clear();
    // Sensitive tab data never remains in the next tab's snapshot; common
    // alerts ('*') and frame (header) data are shown on every tab.
    for (const [key, reader] of Object.entries(readers)) if (reader.tab !== '*' && !framed(key) && !(activityOnly && key === 'activity')) sections[key] = idle();
    route = next;
    // A route that fixes the header graph (Documents, LONG) never shows the other memory's drawing,
    // even for the time its own read takes; an undecided one keeps what is loaded until decided.
    const sourced = Object.entries(readers).find(([, reader]) => reader.source);
    if (sourced && fixedSource(sourced[1]) !== null) useGraphSource(sourced[0], fixedSource(sourced[1]));
    options.onSelect?.(next, navigation);
    crumbs();
    emit();
    return activityOnly ? readSection('activity', ctx => readers.activity.select(ctx, sections.activity.data), revision, true)
      : refresh({ frame: false });
  }
  async function act(name, input) {
    const action = owns(actions, name) ? actions[name] : null;
    if (!current() || !action || pendingActions.has(name)
        || (action.allowed && action.allowed(callerIdentity()) !== true)) return { status: 'unavailable' };
    const controller = new AbortController();
    pendingActions.set(name, controller);
    const ctx = context(controller, revision);
    emit();
    try {
      const result = await action.run(ctx, input);
      return ctx.isCurrent() ? result : { status: 'stale' };
    } catch {
      return { status: ctx.isCurrent() ? 'error' : 'stale' };
    } finally {
      if (pendingActions.get(name) === controller) pendingActions.delete(name);
      emit();
    }
  }
  function dispose() {
    if (disposed) return;
    disposed = true;
    revision += 1;
    cancelReads();
    for (const controller of pendingActions.values()) controller.abort();
    pendingActions.clear();
    mount.signal?.removeEventListener('abort', dispose);
    breadcrumb(null, identity);
  }
  mount.signal?.addEventListener('abort', dispose, { once: true });
  crumbs();
  emit();
  return Object.freeze({ identity, current, snapshot, refresh, select, act, dispose });
}
