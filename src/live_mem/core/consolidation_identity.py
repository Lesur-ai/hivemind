"""Caller-bound display metadata for already visible consolidation jobs."""

from functools import cache
from types import SimpleNamespace

from ..auth.context import is_browser, is_native, read_authority
from .auth_policy import (
    store_browser_identity,
    store_credential_actions,
    store_current_operator_grant,
    store_managed_identity,
    store_user_actions,
)


def _candidates(jobs):
    return [
        job for job in jobs
        if isinstance(job, dict) and not job.get('redacted')
        and job.get('kind') == 'consolidation' and job.get('guarantee') == 'durable'
        and (job.get('scope') == 'agent' and job.get('agent') or hasattr(job, 'note_author_refs'))
    ]


def _viewer(info):
    """What the caller may see of agents and their owners now, or ``None``.

    ACCESS-3 exposes the current user's agents and, for a current browser
    operator, the tenant inventory. A credential has only its own agent
    identity. Only a user display name can identify an owner. Consolidation
    jobs and the space roster (#2159) share this one rule.
    """
    from .auth_runtime import get_auth_runtime

    runtime = get_auth_runtime()
    if runtime is None or runtime.state != 'ready':
        return None
    reader, now = runtime.authority_reader(), runtime.clock()
    browser = is_browser(info)
    operator = False
    if browser:
        viewer = store_browser_identity(reader, dict(info), now)
        if viewer.tenant_id is None:
            return None
    else:
        oauth = getattr(runtime.native, 'oauth', None)
        policy = oauth.policy if oauth is not None else None
        viewer = store_managed_identity(
            reader, dict(info), now, issuer=policy.issuer if policy else None,
            audience=policy.resource if policy else None,
        )
    tenant, principal = viewer.tenant_id, viewer.principal_id
    scoped = reader.scoped(tenant)
    if browser:
        member = scoped.get('tenant_members', (tenant, principal))
        if member is None or member['revoked_at'] is not None:
            return None
        session = scoped.get('browser_sessions', (viewer.credential_id,))
        grant = store_current_operator_grant(reader, session, runtime)
        operator = grant is not None and grant['revoked_at'] is None

    @cache
    def actions(space):
        if browser:
            return store_user_actions(scoped, principal, space)
        return store_credential_actions(reader, viewer, space)

    @cache
    def active_agent(agent_id):
        if not browser and agent_id != principal:
            return None
        agent = scoped.get('agents', (agent_id,))
        return agent if agent is not None and agent['status'] == 'active' else None

    @cache
    def owner_name(owner_id):
        if not operator:
            return None
        owner = scoped.get('users', (owner_id,))
        member = scoped.get('tenant_members', (tenant, owner_id))
        if (owner is not None and owner['status'] in ('active', 'pending') and owner['display_name']
                and member is not None and member['revoked_at'] is None):
            return owner['display_name']
        return None

    def owned_identity(selected):
        """``(display, owner id shown)``; the owner id only when a person is shown."""
        agent = active_agent(selected)
        if agent is None:
            return None, None
        owner_id = agent['owner_user_id']
        if browser and not operator and owner_id != principal:
            return None, None
        display = {'kind': agent['kind'], 'display_name': agent['name']}
        if browser and agent['kind'] == 'owned':
            if owner_id == principal:
                display['owned_by_viewer'] = True
                return display, owner_id
            if name := owner_name(owner_id):
                display['owner_display_name'] = name
                return display, owner_id
        return display, None

    def identity(selected):
        return owned_identity(selected)[0]

    @cache
    def author(ref):
        if ref is not None:
            agent_id, owner_id = ref
            agent = active_agent(agent_id)
            # Do not use a reassignment to identify the author of an old note.
            if agent is not None and agent['owner_user_id'] == owner_id:
                if agent['kind'] == 'system' and owner_id is None:
                    return ('system', None), {'kind': 'system'}
                if agent['kind'] == 'owned' and owner_id is not None:
                    if not browser or owner_id == principal:
                        return ('agent', agent_id), {'kind': 'agent', 'name': agent['name']}
                    if name := owner_name(owner_id):
                        return ('user', owner_id), {'kind': 'user', 'name': name}
                    # #2863: a browser reader of the job already sees this agent's name
                    # in the space roster and SHORT. An owner it may not see must not
                    # hide the agent; the owner itself stays hidden.
                    return ('other_agent', agent_id), {'kind': 'other_agent', 'name': agent['name']}
        return ('unavailable', None), {'kind': 'unavailable'}

    def note_authors(refs):
        return list(dict(author(tuple(ref) if ref is not None else None) for ref in refs).values())

    def agent_names():
        """``agent_id -> current name`` of the agents this caller may name now (#3382).

        The rule of ``author`` (#2863): a browser member of the tenant gets the
        name of every active agent of the tenant, a credential only its own.
        The caller applies a name only to an agent whose notes it may already
        read, where that agent's name is already shown (roster, SHORT, lanes).
        One scan of the tenant's agents; no owner and no other field leaves here.
        """
        if browser:
            return {agent['agent_id']: agent['name'] for agent in scoped.scan('agents')
                    if agent['status'] == 'active' and agent['name']}
        own = active_agent(principal)
        return {principal: own['name']} if own is not None and own['name'] else {}

    return SimpleNamespace(actions=actions, identity=identity, owned_identity=owned_identity,
                           note_authors=note_authors, principal=principal,
                           sees_every_owner=browser and operator, agent_names=agent_names)


def _read_selected_agents(info, jobs):
    viewer = _viewer(info)
    if viewer is None:
        return {}
    actions, identity, note_authors, principal = (
        viewer.actions, viewer.identity, viewer.note_authors, viewer.principal)
    projected = {}
    for job in jobs:
        allowed = actions(job['space_id'])
        if 'read' not in allowed or job['requested_by'] != principal and 'manage' not in allowed:
            continue
        metadata = {}
        if job.get('scope') == 'agent' and job.get('agent'):
            if (selected := identity(job['agent'])) is not None:
                metadata['selected_agent'] = selected
        if hasattr(job, 'note_author_refs'):
            metadata['note_authors'] = note_authors(job.note_author_refs)
        if metadata:
            projected[job['job_id']] = metadata
    return projected


async def _selected_agents(info, jobs):
    if not is_native(info) or not (jobs := _candidates(jobs)):
        return {}
    try:
        return await read_authority(_read_selected_agents, info, jobs)
    except Exception:
        # Identity data is optional. Never convert an accepted enqueue or a
        # readable job into a failure when its display metadata cannot be read.
        return {}


def _with_identity(job, selected):
    if job is None:
        return None
    metadata = selected.get(job.get('job_id'))
    return {**job, **(metadata or {})} if metadata or hasattr(job, 'note_author_refs') else job


async def project_job_identity(info, job):
    selected = await _selected_agents(info, (job,))
    return _with_identity(job, selected)


async def project_lane_identities(info, lanes):
    jobs = [job for lane in lanes
            for job in (lane.get('running_job'), *lane.get('queued_jobs', ()), *lane.get('latest_jobs', ()))]
    selected = await _selected_agents(info, jobs)
    if not selected and not any(hasattr(job, 'note_author_refs') for job in jobs):
        return lanes
    return [
        {
            **lane,
            'running_job': _with_identity(lane.get('running_job'), selected),
            'queued_jobs': [_with_identity(job, selected) for job in lane.get('queued_jobs', ())],
            'latest_jobs': [_with_identity(job, selected) for job in lane.get('latest_jobs', ())],
        }
        for lane in lanes
    ]


def _read_agent_names(info):
    viewer = _viewer(info)
    return None if viewer is None else viewer.agent_names()


async def current_agent_names(info):
    """``agent_id -> current name`` for one caller, read now in one authority read, or ``None`` (#3382).

    Analytics shows an agent under this name instead of the label stored with
    its notes. Names are optional: a caller outside the store (legacy token,
    local mode) or a failed read gives ``None`` and the stored labels stay.
    """
    if not is_native(info):
        return None
    try:
        return await read_authority(_read_agent_names, info)
    except Exception:
        return None


PERSON_FIELDS = ('owned_by_viewer', 'owner_display_name')


def _read_roster_people(info, space_id, agent_ids):
    viewer = _viewer(info)
    if viewer is None or 'read' not in viewer.actions(space_id):
        return {}, None
    people, owners = {}, set()
    for agent_id in agent_ids:
        display, owner = viewer.owned_identity(agent_id)
        if display is None or owner is None:
            continue
        people[agent_id] = {key: display[key] for key in PERSON_FIELDS if key in display}
        owners.add(owner)
    # A count of people is given only to a viewer who sees every owner.
    return people, len(owners) if viewer.sees_every_owner else None


async def project_roster_people(info, space_id, roster):
    """Add the person behind each agent the caller may already see (#2159).

    The roster from ``SpaceService.get_info`` never carries a person. Here a
    browser viewer's own agents get ``owned_by_viewer`` and a current browser
    operator gets ``owner_display_name`` for the others, exactly as on the
    consolidation lanes. Native credentials and local mode never get a person;
    ``users_count`` stays ``None`` unless the viewer sees every owner.
    """
    if not isinstance(roster, dict) or not isinstance(roster.get('agents'), list):
        return roster
    rows = [{key: value for key, value in row.items() if key not in PERSON_FIELDS}
            for row in roster['agents'] if isinstance(row, dict)]
    base = {**roster, 'agents': rows, 'users_count': None}
    ids = list(dict.fromkeys(row['agent_id'] for row in rows if type(row.get('agent_id')) is str))
    if not ids or not is_native(info):
        return base
    try:
        people, users = await read_authority(_read_roster_people, info, space_id, ids)
    except Exception:
        return base  # identity data is optional, as on the lanes
    return {**base, 'users_count': users,
            'agents': [{**row, **people.get(row.get('agent_id'), {})} for row in rows]}
