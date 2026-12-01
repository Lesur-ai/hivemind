/* One active Portal view; consumers own their reads and guard painting with isCurrent. */
const PortalRefresh = (() => {
    const KEY = 'hivemind.portal.autoRefresh';
    const defaults = () => ({ enabled: false, intervalSeconds: 15 });
    function validate(value) {
        return value && typeof value === 'object' && !Array.isArray(value)
            && Object.keys(value).length === 2
            && Object.hasOwn(value, 'enabled') && Object.hasOwn(value, 'intervalSeconds')
            && typeof value.enabled === 'boolean' && [15, 30, 60].includes(value.intervalSeconds)
            ? { enabled: value.enabled, intervalSeconds: value.intervalSeconds } : defaults();
    }
    let preference;
    try { preference = validate(JSON.parse(localStorage.getItem(KEY))); }
    catch (_) { preference = defaults(); }
    let sessionActive = false;
    let current = null;
    let timer = null;
    let wasHidden = document.hidden;
    let healthReader = null, healthDue = null, healthFlight = null;
    const HEALTH_INTERVAL_MS = 30000;

    function owned(owner) {
        return !!owner && sessionActive && current === owner
            && AdminRouter.epoch === owner.epoch
            && sessionGenerationIsCurrent(owner.sessionGeneration);
    }
    function eligible(owner) {
        if (!owned(owner) || !owner.follow) return false;
        try { return owner.canAuto() === true; }
        catch (_) { return false; }
    }
    function state() {
        const available = owned(current);
        return {
            ...preference, available, eligible: eligible(current),
            busy: available && !!current.flight,
            error: available ? current.error : null,
            lastSuccess: available ? current.lastSuccess : null,
        };
    }
    function notify() { document.dispatchEvent(new CustomEvent('portal:refresh-change')); }
    function cancelTimer() {
        if (timer !== null) clearTimeout(timer);
        timer = null;
    }
    function readHealth() {
        if (!sessionActive || document.hidden || !healthReader || healthFlight) return;
        healthDue = null;
        const flight = Promise.resolve().then(() => {
            if (sessionActive && !document.hidden && healthFlight === flight) return healthReader();
        }).catch(() => {}).finally(() => {
            if (healthFlight !== flight) return;
            healthFlight = null;
            healthDue = Date.now() + HEALTH_INTERVAL_MS;
            schedule(current);
        });
        healthFlight = flight;
    }
    function setHealthReader(reader) {
        healthReader = reader;
        healthDue = Date.now() + HEALTH_INTERVAL_MS;
        schedule(current);
    }
    function schedule(owner) {
        cancelTimer();
        if (!sessionActive || document.hidden) return;
        const now = Date.now();
        if (preference.enabled && eligible(owner) && !owner.flight && owner.nextReadAt === null) {
            const seconds = Math.min(preference.intervalSeconds * (2 ** Math.min(owner.failures, 4)), 120);
            owner.nextReadAt = now + seconds * 1000;
        }
        const viewDue = preference.enabled && eligible(owner) && !owner.flight ? owner.nextReadAt : null;
        const healthNext = healthReader && !healthFlight ? healthDue : null;
        const due = [viewDue, healthNext].filter(value => value !== null);
        if (!due.length) return;
        timer = setTimeout(() => {
            timer = null;
            const now = Date.now();
            if (healthNext !== null && healthNext <= now) readHealth();
            if (viewDue !== null && viewDue <= now) run(owner, true).catch(() => {});
            schedule(current);
        }, Math.max(0, Math.min(...due) - now));
    }
    // `request` is an optional consumer-owned hint (#781) passed to its reader;
    // the shell and timers call without one. A busy cycle never takes a request.
    function run(owner, automatic, request) {
        if (!owned(owner)) return Promise.resolve();
        if (document.hidden) {
            if (!automatic) owner.manualPending = true;
            return Promise.resolve();
        }
        if (automatic && (!preference.enabled || !eligible(owner))) return Promise.resolve();
        if (owner.flight) return owner.flight;
        owner.manualPending = false;
        owner.nextReadAt = null;
        cancelTimer();
        const automaticGeneration = owner.automaticGeneration;
        const isCurrent = () => owned(owner) && (!automatic
            || (preference.enabled && owner.automaticGeneration === automaticGeneration));
        owner.flight = Promise.resolve().then(() => {
            if (!isCurrent()) return;
            if (document.hidden) {
                if (!automatic) owner.manualPending = true;
                return { skipped: true };
            }
            return owner.refresh(request === undefined ? { automatic, isCurrent } : { automatic, isCurrent, request });
        }).then(result => {
            if (!isCurrent() || result?.skipped === true) return result;
            owner.lastSuccess = Date.now();
            owner.error = null;
            owner.failures = 0;
            owner.follow = result?.follow !== false;
            return result;
        }, error => {
            if (isCurrent()) {
                // Keep transport payloads and potentially sensitive messages out of shared UI state.
                owner.error = 'Refresh failed';
                owner.failures += 1;
            }
            throw error;
        }).finally(() => {
            owner.flight = null;
            owner.nextReadAt = null;
            // Re-enabling during a cancelled read requests a new cycle after it settles.
            if (owned(owner) && owner.manualPending && !document.hidden) run(owner, false).catch(() => {});
            else if (isCurrent() || (owned(owner) && owner.restartRequested)) schedule(owner);
            owner.restartRequested = false;
            if (owned(owner)) notify();
        });
        schedule(owner);
        notify();
        return owner.flight;
    }
    function clearRoute() {
        cancelTimer();
        current = null;
        schedule(null);
        notify();
    }
    function configure(value) {
        preference = validate(value);
        try { localStorage.setItem(KEY, JSON.stringify(preference)); }
        catch (_) { preference = defaults(); }
        if (owned(current)) {
            current.nextReadAt = null;
            if (!preference.enabled) current.automaticGeneration += 1;
            current.restartRequested = preference.enabled && !!current.flight;
        }
        schedule(current);
        notify();
    }
    function register({ refresh, canAuto = () => true }, ctx) {
        cancelTimer();
        current = {
            refresh, canAuto, epoch: ctx.epoch, sessionGeneration: ctx.sessionGeneration,
            follow: true, flight: null, nextReadAt: null, failures: 0, error: null, lastSuccess: null,
            automaticGeneration: 0, restartRequested: false, manualPending: false,
        };
        schedule(current);
        notify();
    }
    function beginSession() {
        clearRoute();
        sessionActive = true;
        healthDue = Date.now() + HEALTH_INTERVAL_MS;
        schedule(current);
    }
    function endSession({ logout = false } = {}) {
        sessionActive = false;
        healthFlight = null;
        healthDue = null;
        clearRoute();
        if (logout) configure({ ...preference, enabled: false });
    }
    document.addEventListener('visibilitychange', () => {
        const returning = wasHidden && !document.hidden;
        wasHidden = document.hidden;
        if (document.hidden) cancelTimer();
        else if (returning) {
            readHealth();
            if (owned(current) && current.manualPending) run(current, false).catch(() => {});
            else if (preference.enabled && eligible(current)) run(current, true).catch(() => {});
            schedule(current);
        }

    });
    return { register, setHealthReader, refresh: request => run(current, false, request), configure, beginSession, endSession, clearRoute, state };
})();
