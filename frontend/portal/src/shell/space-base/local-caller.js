// #2915: the one presentation rule for the caller of a local deployment (HIVEMIND_AUTH=off).
// That caller is `local_declared`: it has no permission entry and no browser session, so the
// permission floors of authenticated mode never match it. What it may run is the local profile
// (AUTH_LOCAL_NONE_V170, profile L), which the legacy host already mirrors per tool in
// `toolCapabilityHint` (src/live_mem/static/js/admin/legacy-host.js). Every space-base guard asks
// this rule for its local branch and keeps its authenticated check unchanged. Presentation only:
// the server decides each call.

export const localCaller = caller => caller?.caller_kind === 'local_declared';

/** True only for a local caller whose profile admits `tool`; false for every other caller. */
export const localAllows = (caller, tool) => localCaller(caller) && typeof tool === 'string' && !!tool
  && globalThis.toolCapabilityHint?.(tool, caller)?.available === true;
