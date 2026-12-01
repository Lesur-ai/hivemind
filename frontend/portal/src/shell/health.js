// Same contract as the old shell's header health (ADMIN_CONSOLE_DESIGN §18.3,
// #699): the anonymous GET /health read is replaced on every read, and an
// unknown shape or a failed read is "Health unavailable", never stale success.
const OVERALL = {
  healthy: ['ok', 'Storage · Inference healthy'],
  degraded: ['warn', 'Services degraded'],
  unhealthy: ['error', 'Services unhealthy'],
};
const SERVICES = [['s3', 'Storage'], ['llmaas', 'Inference']];
const SERVICE_STATES = { ok: ['ok', 'OK'], warning: ['warn', 'Warning'], error: ['error', 'Error'] };
const VERSION_RE = /^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$/;

export function healthVersion(health) {
  return health && typeof health.version === 'string' && VERSION_RE.test(health.version) ? health.version : '';
}

export function healthIsFresh(health) {
  return health?.freshness === 'fresh' && Number.isFinite(Date.parse(health.expires_at)) && Date.parse(health.expires_at) > Date.now();
}

/** Pills of one read: [{ severity, label }], first the overall state. */
export function healthPills(health) {
  if (!healthIsFresh(health)) return [{ severity: 'warn', label: health?.freshness === 'stale' || health?.freshness === 'fresh' ? 'Health stale' : 'Health unavailable' }];
  const status = health && typeof health.status === 'string' ? health.status : '';
  if (!Object.hasOwn(OVERALL, status)) return [{ severity: 'warn', label: 'Health unavailable' }];
  const [severity, label] = OVERALL[status];
  if (status === 'healthy') return [{ severity, label }];
  const services = health.services && typeof health.services === 'object' ? health.services : {};
  // #3133: a server that reports held jobs adds their pill; an older one reports none.
  const shown = services.jobs && typeof services.jobs === 'object' ? [...SERVICES, ['jobs', 'Consolidation']] : SERVICES;
  return [{ severity, label }, ...shown.map(([key, name]) => {
    const value = services[key] && typeof services[key].status === 'string' ? services[key].status : '';
    const [serviceSeverity, word] = Object.hasOwn(SERVICE_STATES, value) ? SERVICE_STATES[value] : ['neutral', 'Unknown'];
    return { severity: serviceSeverity, label: `${name} ${word}` };
  })];
}

export function clockTime(date) {
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

export function uptime(seconds) {
  if (typeof seconds !== 'number' || Number.isNaN(seconds)) return '';
  const totalMin = Math.floor(seconds / 60);
  const days = Math.floor(totalMin / 1440);
  const hours = Math.floor((totalMin % 1440) / 60);
  const mins = totalMin % 60;
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${mins}m`;
  return `${mins}m`;
}

export function serviceSeverity(status) {
  return status === 'ok' ? 'ok' : status === 'warning' ? 'warn' : status === 'error' ? 'error' : 'neutral';
}
