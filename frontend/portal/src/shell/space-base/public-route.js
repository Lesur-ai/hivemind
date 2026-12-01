import { legacySpaceRoute, spaceRoute, validSpaceId } from './contracts.js';
import { activityCriteria } from './activity-route.js';

// #1874: per-space administration has one home, Settings. Its historical
// routes stay contextual entry points that focus the matching section.
// #2122: `access` is no longer one of them; it opens the Space Access tab.
const SETTINGS_ALIASES = Object.freeze({ backups: 'backups', maintenance: 'maintenance' });
export function publicSettingsSection(params) {
  if (!validSpaceId(params?.spaceId)) return null;
  return Object.hasOwn(SETTINGS_ALIASES, params.tab ?? '') ? SETTINGS_ALIASES[params.tab] : null;
}

// The existing Space tabs own reading, source content, work monitoring and
// administration. Other accessory routes retain their complete renderer until their own cutover.
export function publicSpaceRoute(params) {
  if (!validSpaceId(params?.spaceId)) return null;
  if (!params.tab || params.tab === 'overview') return spaceRoute();
  if (params.tab === 'rules' || params.tab === 'settings' || publicSettingsSection(params)) return spaceRoute('settings');
  if (params.tab === 'access') return spaceRoute('access');
  if (params.tab === 'activity') return spaceRoute('activity', null, activityCriteria(new URLSearchParams(params.query || '')));
  if (params.tab === 'consolidation') return spaceRoute('activity', null, { family: 'consolidation' });
  if (params.tab === 'documents' && params.panel === 'jobs') return spaceRoute('activity', null, { source: 'documents', family: 'indexing' });
  if (params.tab === 'long' && params.panel === 'pending') return spaceRoute('activity', null, { family: 'pending' });
  if (params.tab === 'long' && params.panel === 'graph') return spaceRoute('memory', 'long', null, true);
  // #2121: each ontology is shown with its content, no longer in Settings.
  if (params.tab === 'long' && params.panel === 'ontology') return spaceRoute('memory', 'long');
  if (params.tab === 'documents' && params.panel === 'ontology') return spaceRoute('documents');
  if (params.tab === 'documents' && params.panel === 'graph') return spaceRoute('documents', null, null, true);
  if (params.tab === 'memory' && ['short', 'mid', 'long'].includes(params.tier)) {
    return spaceRoute('memory', params.tier, null, false, params.shortAgent);
  }
  // The catalogue is the Documents tab.
  if (params.tab === 'documents' && (params.panel === undefined || params.panel === 'documents')) return spaceRoute('documents');
  return null;
}

export function publicSpaceHash(spaceId, route) {
  if (route.graph) {
    if (!validSpaceId(spaceId)) throw new TypeError('Invalid Space identity');
    return `#/spaces/${encodeURIComponent(spaceId)}/${route.tab === 'documents' ? 'documents' : 'long'}/graph`;
  }
  if (route.tab === 'overview') {
    if (!validSpaceId(spaceId)) throw new TypeError('Invalid Space identity');
    return `#/spaces/${encodeURIComponent(spaceId)}`;
  }
  const hash = legacySpaceRoute(spaceId, route);
  return route.shortAgent ? `${hash}?${new URLSearchParams({ agent: route.shortAgent })}` : hash;
}

export function publicSpaceParams(spaceId, route) {
  if (route.graph) return { spaceId, tab: route.tab === 'documents' ? 'documents' : 'long', tier: 'long', panel: 'graph' };
  return { spaceId, tab: route.tab, ...(route.tier ? { tier: route.tier } : {}),
    ...(route.shortAgent ? { shortAgent: route.shortAgent } : {}),
    ...(route.tab === 'activity' ? { query: new URLSearchParams(Object.entries(route.activity || {}).map(([k, v]) => [k, String(v)])).toString() } : {}) };
}

// `access: false` leaves the Access tab out: local mode has no IAM, and its
// direct route already answers that the screen is not applicable there.
export function publicSpaceComposition(route, onSelect, settingsSection = null, { access = true } = {}) {
  return { route, onSelect, settingsSection, publicRoute: true, headerCountSource: 'documentary', midBank: true, activity: { limit: 50, monitor: true },
    overview: {}, memory: {}, modules: ['long', 'graph', ...(access ? ['access'] : []), 'settings'] };
}
