// Memory Operations (#2195): a faithful fake of the operator read (#2194, GET /api/auth17/browser/operations), of the
// operator's space setup defaults (GET space-setup?space=) and of the access actions the screen sends (grants,
// grant_remove, space-settings #2196), shaped as src/live_mem/core/auth_portal.py and auth_operator_settings.py answer.
// The data mirrors the validated mockup (DESIGN/hivemind/plans/PLAN-2195-memory-operations/); it is synthetic.
import { ORIGIN } from './portal-634.mjs';
import { access, id } from './single-login-1593.mjs';

const hoursAgo = hours => new Date(Date.now() - hours * 3600000).toISOString().replace(/\.\d+Z$/, '.000Z');
const created = '2026-09-01T08:00:00.000000Z';
// One kind's counters as space_outcomes returns them; `null`: the kind is not measured (never zero).
const kind = (failed, succeeded, last = null, category = null, extra = {}) => ({ succeeded, failed, partial: 0,
  last_failure_at: last, last_failure_category: category, complete: true, ...extra });
const grant = (n, recipient_kind, recipient_id, level) => ({ grant_id: id(n), recipient_kind, recipient_id,
  actions: { read: ['read'], write: ['read', 'write'], manage: ['manage', 'read', 'write'] }[level] });
const settings = (extra = {}) => ({ mid_file_threshold_bytes: null, mid_archive_enabled: null,
  // #3721: the instance setting applies; the state is the producer's last check.
  automatic_consolidation: { source: 'instance', threshold: 20, override: null, state: 'waiting', reason: 'below_threshold' },
  maintenance: { paused: false, scope: null, mode: null, paused_at: null }, ...extra });
const space = (space_id, project_id, operations, accesses = [], extra = {}) => ({ space_id, kind: 'common', status: 'active',
  created_at: created, owner: null, project_id, binding_id: project_id ? `${space_id}-binding` : null, accesses, settings: settings(), operations, ...extra });

export const BILLING = id(401);
export const DESIGN = id(402);
export const people = {
  users: [
    { user_id: id(2), display_email: 'owner@example.org', display_name: 'Owner', status: 'active', sign_in: {}, effective_rights: [] },
    { user_id: id(31), display_email: 'camille.roy@lesur.example', display_name: 'Camille Roy', status: 'active', sign_in: {}, effective_rights: [] },
    { user_id: id(32), display_email: 'ines.bernard@lesur.example', display_name: 'Inès Bernard', status: 'active', sign_in: {}, effective_rights: [] },
    { user_id: id(33), display_email: 'sara.ndiaye@lesur.example', display_name: 'Sara Ndiaye', status: 'active', sign_in: {}, effective_rights: [] },
  ],
  groups: [
    { group_id: id(301), display_name: 'Billing team', status: 'active', source: 'local', can_manage_members: true },
    { group_id: id(302), display_name: 'Design', status: 'active', source: 'local', can_manage_members: true },
  ],
  agents: [{ agent_id: id(501), display_name: 'codex-billing', status: 'active', association_kind: 'user', associated_principal_id: id(31), association_revision: 1, effective_rights: [] }],
};
export const operatorAccess = () => ({ ...access(true), ...people });

// The operator read of the selected tenant over one period.
export function operations(window = '7d') {
  return {
    tenant_id: id(201),
    projects: [{ project_id: DESIGN, name: 'Design system', accesses: [] },
      { project_id: BILLING, name: 'Billing platform', accesses: [grant(610, 'group', id(301), 'read'), grant(611, 'user', id(31), 'manage')] },
      // A project no space is in yet.
      { project_id: id(403), name: 'Research', accesses: [] }],
    spaces: [
      space('billing-api', BILLING, { consolidation: kind(2, 46, hoursAgo(5), 'inference_timeout'), compaction: kind(0, 6), ingestion: kind(0, 12) },
        [grant(601, 'group', id(301), 'write'), grant(602, 'user', id(31), 'manage'), grant(603, 'agent', id(501), 'write')]),
      // Only measured kinds contribute to the recorded count.
      space('billing-webhooks', BILLING, { consolidation: kind(0, 21, null, null, { complete: false }), compaction: kind(0, 3), ingestion: null }, [grant(604, 'group', id(301), 'write')],
        { settings: settings({ automatic_consolidation: { source: 'space', threshold: 0, override: 0, state: 'disabled', reason: 'disabled_by_space' } }) }),
      space('tax-engine', BILLING, { consolidation: kind(4, 9, hoursAgo(26), 'invalid_output'), compaction: kind(1, 1, hoursAgo(50), 'storage_unavailable'), ingestion: kind(0, 4) },
        [grant(605, 'group', id(301), 'write'), grant(606, 'user', id(32), 'read')],
        { settings: settings({ mid_file_threshold_bytes: 49152, mid_archive_enabled: false,
          automatic_consolidation: { source: 'space', threshold: 20, override: 20, state: 'ready', reason: 'waiting_for_lane' } }) }),
      // One partial result: it counts in the total, not in the failures.
      space('ds-tokens', DESIGN, { consolidation: kind(0, 14, null, null, { partial: 1 }), compaction: kind(0, 2), ingestion: kind(0, 0) }, [grant(607, 'group', id(302), 'manage')]),
      space('ds-storybook', DESIGN, { consolidation: kind(0, 8), compaction: null, ingestion: null }, [grant(608, 'group', id(302), 'manage')]),
      // Nothing is counted for this space (its history cannot be verified): every measure reads "—".
      space('research-notes', null, null, [grant(609, 'user', id(33), 'manage')]),
      space('camille-personal', null, { consolidation: kind(1, 10, hoursAgo(144), 'inference_timeout'), compaction: kind(0, 1), ingestion: null }, [],
        { kind: 'personal', owner: { user_id: id(31), display_name: 'Camille Roy' }, settings: settings() }),
    ],
    operations: { status: 'partial', as_of: new Date().toISOString(), window: { name: window, from: hoursAgo(168), to: new Date().toISOString(), timezone: 'UTC' } },
  };
}

// Serves the operator read, the setup defaults and the access actions; records every write in `state.posts`.
// `state.answer(body)` may return a refusal `{ status, error }` for one write; otherwise the write applies to the data.
export async function serveMemoryOperations(page, state) {
  state.posts = state.posts || [];
  state.reads = state.reads || [];
  state.data = state.data || operations();
  await page.route(url => url.pathname === '/api/auth17/browser/operations', route => {
    const query = new URL(route.request().url()).searchParams;
    const rows = [...state.data.spaces].sort((a, b) => a.space_id < b.space_id ? -1 : 1);
    if (query.has('health_after') || query.has('health_space')) {
      if (state.refuse) return route.fulfill({ status: 403, json: { error: 'control_authority' } });
      const selected = query.has('health_space') ? rows.filter(s => query.getAll('health_space').includes(s.space_id))
        : rows.filter(s => s.space_id > query.get('health_after'));
      state.healthReads ??= [];
      state.healthReads.push(query.toString());
      const hold = state.holdHealth?.(query);
      const answer = () => state.failHealth?.(query) ? route.fulfill({ status: 503, json: {error: 'control_state'} })
        : route.fulfill({ json: { tenant_id: state.data.tenant_id,
        next_space: selected.length > 8 ? selected[7].space_id : null,
        spaces: selected.slice(0, 8).filter(s => !state.omitHealth?.(s)).map(s => ({space_id: s.space_id, created_at: s.created_at,
          health: s.health || {complete: true, incidents: []}})) } });
      return hold ? hold.then(answer) : answer();
    }
    const window = query.get('window');
    state.reads.push(window);
    if (state.refuse) return route.fulfill({ status: 403, json: { error: 'control_authority' } });
    if (state.failStatus) return route.fulfill({ status: state.failStatus, json: { error: 'control_state' } });
    const hold = state.hold;
    const cursor = query.get('page_after') || '';
    const [spaceAfter, projectAfter] = cursor.split('~');
    const page = !cursor || spaceAfter ? rows.filter(s => s.space_id > spaceAfter) : [];
    const projects = (!cursor || projectAfter ? state.data.projects : []).filter(p => p.project_id > (projectAfter || ''))
      .sort((a, b) => a.project_id < b.project_id ? -1 : 1);
    const nextSpace = page.length > 64 ? page[63].space_id : '';
    const nextProject = projects.length > 64 ? projects[63].project_id : '';
    const answer = () => route.fulfill({ json: { ...state.data, projects: projects.slice(0, 64),
      spaces: page.slice(0, 64).map(({health, ...s}) => s.settings?.automatic_consolidation ? { ...s, settings: { ...s.settings,
        automatic_consolidation: (({ state: _state, reason: _reason, ...setting }) => setting)(s.settings.automatic_consolidation) } } : s), next_page: nextSpace || nextProject ? nextSpace + '~' + nextProject : null,
      operations: { ...state.data.operations, window: { ...state.data.operations.window, name: window } } } });
    return hold ? hold.then(answer) : answer();
  });
  // #3721: the list carries each space's automatic setting only; the opened space's state comes with its setup read
  // (the fixture keeps it on the row as `state`/`reason` and serves it here).
  state.setupReads = state.setupReads || [];
  await page.route(url => url.pathname === '/api/auth17/browser/space-setup', route => {
    const space = new URL(route.request().url()).searchParams.get('space');
    state.setupReads.push(space);
    const automatic = state.data.spaces.find(row => row.space_id === space)?.settings?.automatic_consolidation;
    return route.fulfill({ json: {
      agents: [], short_threshold: 20, mid_file_threshold_bytes: 24576, mid_archive_eligibility: 'eligible',
      ...(automatic?.state ? { automatic_consolidation: { state: automatic.state, reason: automatic.reason } } : {}) } });
  });
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const body = route.request().postDataJSON();
    state.posts.push(body);
    const refusal = state.answer?.(body);
    if (refusal) return route.fulfill({ status: refusal.status, json: { error: refusal.error } });
    const request = body.request;
    const spaces = state.data.spaces;
    const projects = state.data.projects;
    if (body.route === 'grants') {
      const row = request.resource.resource_kind === 'project' ? projects.find(item => item.project_id === request.resource.resource_id)
        : spaces.find(item => item.space_id === request.resource.resource_id);
      // store_space_grant: a grant bound to an incarnation is refused when the space is not that incarnation any more.
      if ('space_incarnation' in request && row?.created_at !== request.space_incarnation) {
        return route.fulfill({ status: 403, json: { error: 'control_authority' } });
      }
      row.accesses.push({ grant_id: id(700 + state.posts.length), recipient_kind: request.recipient_kind, recipient_id: request.recipient_id, actions: request.resource.actions });
    } else if (body.route === 'reductions' && request.tag === 'grant_remove') {
      // #2301 (browser.py grant_remove): `expected` is optional but, when sent, has exactly these keys and a known action set
      // (else control_input, 400); the removal is refused (control_authority, 403) unless the active grant still has that
      // recipient, resource and level.
      const LEVELS = { read: 'read', 'read,write': 'write', 'manage,read,write': 'manage' };
      const levelOf = actions => LEVELS[[...actions].sort().join(',')];
      const expected = request.expected;
      const keys = ['actions', 'recipient_id', 'recipient_kind', 'resource_id', 'resource_kind'];
      if ('expected' in request && (typeof expected !== 'object' || !expected || Object.keys(expected).sort().join() !== keys.join()
          || !Array.isArray(expected.actions) || !levelOf(expected.actions))) {
        return route.fulfill({ status: 400, json: { error: 'control_input' } });
      }
      const holder = [...spaces.map(row => ['space', row.space_id, row]), ...projects.map(row => ['project', row.project_id, row])]
        .find(([, , row]) => row.accesses.some(item => item.grant_id === request.grant_id));
      const current = holder?.[2].accesses.find(item => item.grant_id === request.grant_id);
      if (expected && (!current || expected.recipient_kind !== current.recipient_kind || expected.recipient_id !== current.recipient_id
          || expected.resource_kind !== holder[0] || expected.resource_id !== holder[1] || levelOf(expected.actions) !== levelOf(current.actions))) {
        return route.fulfill({ status: 403, json: { error: 'control_authority' } });
      }
      for (const row of [...spaces, ...projects]) row.accesses = row.accesses.filter(item => item.grant_id !== request.grant_id);
    } else if (body.route === 'projects') {
      // The project ID derives from the parent request (uuid5 server side); any stable new ID will do here.
      const project_id = id(450 + state.posts.length);
      projects.push({ project_id, name: request.display_name, accesses: [] });
      return route.fulfill({ json: { status: 'committed', parent_request_id: body.parent_request_id, project: { project_id, display_name: request.display_name, status: 'active' } } });
    } else if (body.route === 'reductions' && request.tag === 'space_project_rebind') {
      const row = spaces.find(item => item.space_id === request.space_id);
      // _store_rebind: the expected binding, and (#2301) the space incarnation the request names.
      if ((row.binding_id ?? null) !== request.expected_binding_id
          || ('space_incarnation' in request && row.created_at !== request.space_incarnation)) {
        return route.fulfill({ status: 403, json: { error: 'control_authority' } });
      }
      row.project_id = request.new_project_id;
      row.binding_id = request.new_project_id ? `${request.space_id}-binding-${state.posts.length}` : null;
    } else if (body.route === 'space-settings') {
      const row = spaces.find(item => item.space_id === request.space_id);
      const changes = request.changes;
      if ('automatic_consolidation' in changes) row.settings.automatic_consolidation = { ...row.settings.automatic_consolidation,
        source: 'space', threshold: 0, override: 0, state: 'disabled', reason: 'disabled_by_space' };
      else row.settings = { ...row.settings, ...changes };
    }
    return route.fulfill({ json: { status: 'committed', parent_request_id: body.parent_request_id } });
  });
  return state;
}
