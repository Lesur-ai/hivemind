// #3290: reading an access inventory that the server reduced to fit its response budget. Kept out of
// browserAccess.js, which the Space partition also loads and whose script is close to its own size limit.
import { request } from './browserAccess.js';

// #3290: an access inventory over the response budget arrives reduced, with `partial.reduced` naming each
// reduction. Its grants then come in pages, read here to the end so that every grant keeps its actions. A page
// that fails or does not advance leaves the inventory with what was read and the entry that says so.
export async function readAccess(signal) {
  const view = await request('access', undefined, signal);
  const reduced = Array.isArray(view?.partial?.reduced) ? view.partial.reduced : [];
  const page = reduced.find(row => row?.collection === 'grants' && row.reduction === 'paged');
  if (!page) return view;
  const grants = [...view.grants];
  let cursor = page.next;
  try {
    while (cursor !== null) {
      const following = await request(`access?grants_after=${encodeURIComponent(cursor)}`, undefined, signal);
      const rows = Array.isArray(following?.grants) ? following.grants : [];
      const next = following?.grants_next ?? null;
      if (!rows.length || (next !== null && next <= cursor)) break;
      grants.push(...rows);
      cursor = next;
    }
  } catch (failure) {
    if (failure.sessionLost || signal?.aborted) throw failure;
  }
  const remaining = reduced.filter(row => row !== page);
  if (cursor !== null) remaining.push({ ...page, returned: grants.length, next: cursor });
  const { partial, ...rest } = view;
  return { ...rest, grants, ...(remaining.length ? { partial: { ...partial, reduced: remaining } } : {}) };
}

// The notice a reduced inventory shows instead of an error; null for a complete one.
export function partialNotice(view) {
  const reduced = Array.isArray(view?.partial?.reduced) ? view.partial.reduced : [];
  if (!reduced.length) return null;
  const grants = reduced.find(row => row?.collection === 'grants' && row.reduction === 'paged');
  return ['This inventory is too large to show in full.',
    ...(reduced.some(row => row?.reduction === 'effective_rights_omitted')
      ? ['Effective rights are not listed on this screen; check them from a space’s Access tab. Every action stays available.'] : []),
    ...(grants ? [`Only ${grants.returned} of ${grants.total} resource grants could be loaded. Refresh to load the rest.`] : []),
  ].join(' ');
}

// One agent's derived rights, read on demand when the inventory came without them: the agent drawer lists its
// spaces and their actions from these.
export async function readAgentRights(agentId, signal) {
  const result = await request(`access?agent_rights=${encodeURIComponent(agentId)}`, undefined, signal);
  if (!Array.isArray(result?.effective_rights)) throw new Error('The agent’s rights could not be read.');
  return result.effective_rights;
}
