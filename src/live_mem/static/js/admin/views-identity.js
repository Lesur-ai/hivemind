/* #1682: Account (`#/account[/tab]`) and Identity & Groups (`#/identity[/tab]`); #2189 adds
 * Tenants (`#/operator/tenants`) and #2195 Memory Operations (`#/operator/memory`). All are routed screens of the React shell. The native browser-session client
 * in the shell owns every read and action (/api/auth17/browser/*); this module
 * only hands it the empty container of the current route and withdraws it when
 * the route, the session or the epoch ends. No read, token, credential or
 * storage lives here. The legacy token screen was removed by #1740.
 */
(() => {
    const surface = HivemindLegacyHost.identityView;

    function render(scope) {
        return (container, params, ctx) => {
            const mount = ctx.mount;
            if (!surface.external()) {
                container.innerHTML = stateUnavailable('This screen needs the Portal shell.');
                return;
            }
            container.innerHTML = '<div id="identityPage"></div>';
            const target = container.firstElementChild;
            surface.publish({ mount: target, scope, tab: params.tab });
            mount.signal?.addEventListener('abort', () => surface.publish({ mount: null }), { once: true });
        };
    }

    AdminViews.register('account', render('account'));
    AdminViews.register('identity', render('identity'));
    // #2189: Tenants is its own Operator-tools screen; it has no tabs.
    AdminViews.register('tenants', render('tenants'));
    // #2195: Memory Operations, an Operator-tools screen without tabs, served by the same access client.
    AdminViews.register('memory-operations', render('memory'));
})();
