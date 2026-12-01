/* global HivemindLegacyHost, PortalRefresh, READ_ONLY_VIEWS */
// The classic legacy scripts of admin-react.html run before this deferred
// module. Their `const` bindings are not window properties, so the few the
// shell needs are read here by name, once; function declarations (callTool,
// showModal, statusDot...) are read from window at call time.
export const host = typeof HivemindLegacyHost === 'undefined' ? null : HivemindLegacyHost;
export const refreshLoop = typeof PortalRefresh === 'undefined' ? null : PortalRefresh;
export const readOnlyViews = typeof READ_ONLY_VIEWS === 'undefined' ? new Set() : READ_ONLY_VIEWS;
export const router = host ? host.contracts.AdminRouter : null;
export const esc = host ? host.contracts.esc : () => '';
export const legacy = window;
