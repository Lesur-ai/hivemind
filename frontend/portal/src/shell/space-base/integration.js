import React from 'react';
import { Banner } from '@lesur-ai/hivemind-ui';
import { createSpaceController } from './controller.js';
import { SPACE_TABS, spaceRoute, validSpaceId } from './contracts.js';
import { activityComposition } from './Activity.jsx';
import { createCaptureRecovery } from './activity-actions.js';
import { overviewComposition } from './Overview.jsx';
import { createMemoryComposition } from './memory.jsx';
import { midBankComposition } from './mid-composition.js';
import { recoveryModule } from './SpaceRecovery.jsx';
import { longModule } from './long/index.jsx';
import { spaceGraphModule } from './graph/module.jsx';
import { documentCount } from './graph/model.js';
import { documentaryCount, vaultCount } from './documentary.js';
import { activityHash } from './activity-route.js';
import { settingsModule } from './Settings.jsx';
import { accessModule } from './Access.jsx';
import { createSectionFocus } from './settings-data.js';

const own = (object, key) => Object.hasOwn(object, key);

// Closed registry of production child modules (#1519 first). A module adds
// readers, actions and slots; it never replaces a name or a frame action. A module
// may also add Memory tiers (`memoryTiers`, #1517: the LONG panel of the SHORT Memory
// composition) and the pure `headerCounts` adapter; both fail on a clash.
function compose(composition, modules) {
  if (composition.modules === undefined) return composition;
  if (!Array.isArray(composition.modules) || new Set(composition.modules).size !== composition.modules.length
      || composition.modules.some(name => typeof name !== 'string' || !own(modules, name))) return null;
  const readers = { ...composition.readers }, actions = { ...composition.actions }, slots = { ...composition.slots };
  let tiers = null, headerCounts = composition.headerCounts, settingsTree = composition.settingsTree;
  for (const name of composition.modules) {
    const module = modules[name]();
    if (module.settingsTree) settingsTree = true;
    for (const [key, reader] of Object.entries(module.readers || {})) { if (own(readers, key)) return null; readers[key] = reader; }
    for (const [key, action] of Object.entries(module.actions || {})) {
      if (own(actions, key) || key === 'back' || key === 'copy') return null;
      actions[key] = action;
    }
    for (const [tier, panel] of Object.entries(module.memoryTiers || {})) {
      if (own(composition.memory?.tiers || {}, tier) || own(tiers || {}, tier)) return null;
      tiers = { ...tiers, [tier]: panel };
    }
    if (module.headerCounts !== undefined) {
      if (headerCounts !== undefined || typeof module.headerCounts !== 'function') return null;
      headerCounts = module.headerCounts;
    }
    for (const [tab, value] of Object.entries(module.slots || {})) {
      // The header graph and the header question each have a single owner (#1512).
      if (tab === 'graph' || tab === 'ask') { if (own(slots, tab)) return null; slots[tab] = value; continue; }
      // Alerts stay visible when metadata is refused: modules put only their own receipts there.
      if (!SPACE_TABS.includes(tab) && tab !== 'alerts') return null;
      const before = slots[tab];
      slots[tab] = before === undefined ? value : (snapshot, context) => [before, value].map((part, index) =>
        React.createElement(React.Fragment, { key: index }, typeof part === 'function' ? part(snapshot, context) : part));
    }
  }
  return { ...composition, readers, actions, slots, settingsTree, ...(headerCounts ? { headerCounts } : {}),
    ...(tiers ? { memory: { ...composition.memory, tiers: { ...composition.memory?.tiers, ...tiers } } } : {}) };
}

/**
 * Adapt the existing host to the production frame. Not a view registration:
 * SV-SWITCH will choose this renderer. The non-public fixture invokes this
 * same port through host.mountRoute; the current public renderer is intact.
 */
export function createSpaceIntegration({ host, refreshLoop, callTool, publish, breadcrumb,
  transfer = (...args) => window.backupArchiveTransfer(...args), notify = (...args) => window.showToast?.(...args),
  navigate = hash => { location.hash = hash; } }) {
  let active = null;
  let liveMode = null;
  // #1612: a signed-in browser session's rights are per space. `space_info` carries the
  // current actions on this space; they scope only the settings controls (presentation, the
  // server decides every call). Never read for another space, never for token sessions.
  let spaceRights = null;
  // #1874: a historical administration route asks Settings to focus one section.
  const sectionFocus = createSectionFocus();
  const spaceSession = () => {
    const identity = host.session.identity();
    return identity?.auth_mode === 'browser' && active && spaceRights?.spaceId === active.identity.spaceId
      ? { ...identity, permissions: spaceRights.actions } : identity;
  };
  return Object.freeze({
    transition(spaceId, route, settingsSection = null) {
      if (liveMode || !active?.current() || active.identity.spaceId !== spaceId || active.identity.view !== 'space-detail') return false;
      if (settingsSection) sectionFocus.request(settingsSection, spaceId);
      void active.select(route.tab, route.tier, route.activity, undefined, route.graph, route.shortAgent).catch(() => {});
      return true;
    },
    render(container, params, ctx, requested = {}) {
      if (!validSpaceId(params?.spaceId) || !ctx?.mount?.isCurrent()
          || ctx.mount.container !== container || ctx.mount.spaceId !== params.spaceId) return null;
      // Validate before withdrawing the current presentation.
      const route = spaceRoute(requested.route?.tab, requested.route?.tier, requested.route?.activity, requested.route?.graph, requested.route?.shortAgent);
      let documentsStore = null;
      const modules = Object.freeze({
        recovery: () => recoveryModule({ transfer, notify, navigate, session: () => host.session.identity() }),
        long: () => longModule({ onStore: store => { documentsStore = store; } }),
        graph: () => spaceGraphModule({ readerOpen: () => !!documentsStore?.getState().reader, session: () => host.session.identity() }),
        access: () => accessModule({ session: () => host.session.identity() }),
        settings: () => settingsModule({ session: spaceSession, transfer, notify, navigate, focus: sectionFocus,
          readTokens: signal => callTool('admin_list_tokens', { include_revoked: false }, { signal }) }),
      });
      let composition = compose(requested, modules);
      if (!composition) return null;
      // SWITCH chooses where the header's documents count comes from: LONG's catalogue count is
      // otherwise unknown until the Documents tab is read. 'documentary' (#1693) is the documentary
      // status the Overview reads on every tab, whichever graph the header shows; 'graph' is the
      // header graph's own read while that one is documentary.
      if (composition.headerCountSource !== undefined) {
        if (composition.headerCountSource === 'graph' && composition.modules?.includes('graph')) {
          composition = { ...composition, headerCounts: snapshot => ({ documents: documentCount(snapshot), vault: null }) };
        } else if (composition.headerCountSource === 'documentary' && composition.overview) {
          composition = { ...composition, headerCounts: snapshot => ({ documents: documentaryCount(snapshot), vault: vaultCount(snapshot) }) };
        } else return null;
      }
      if (composition.headerCounts !== undefined && typeof composition.headerCounts !== 'function') return null;
      if (composition.midBank) {
        const midBank = midBankComposition();
        composition = { ...composition, readers: { ...midBank.readers, ...composition.readers },
          actions: { ...midBank.actions, ...composition.actions } };
      }
      const captureRecovery = createCaptureRecovery();
      if (composition.activity || composition.overview) {
        const activity = activityComposition({ ...(composition.overview ? { limit: 50 } : {}), ...composition.activity, captureRecovery,
          launch: (info, context) => {
            if (!context.isCurrent() || !ctx.mount.isCurrent()) return;
            window.openConsolidationLauncher({ spaces: [info], lanes: [info.consolidation_queue], spaceId: params.spaceId,
              ctx: { ...ctx, identity: spaceSession() }, onSubmitted: result => {
                if (context.isCurrent() && ctx.mount.isCurrent() && result?.space_id === params.spaceId) {
                  navigate(activityHash(params.spaceId, { family: 'consolidation', job: result.job_id }));
                }
              } });
          } }, spaceSession);
        composition = { ...composition, readers: { ...activity.readers, ...composition.readers },
          actions: { ...activity.actions, ...composition.actions }, slots: { ...activity.slots, ...composition.slots } };
      }
      if (composition.memory) {
        const memory = createMemoryComposition({ identity: spaceSession, ...composition.memory });
        composition = { ...composition, readers: { ...memory.readers, ...composition.readers },
          actions: { ...memory.actions, ...composition.actions }, slots: { ...memory.slots, ...composition.slots } };
      }
      if (composition.overview) {
        const overview = overviewComposition({ ...composition.overview, captureRecovery }, spaceSession);
        const previousAlerts = composition.slots?.alerts;
        if (previousAlerts !== undefined) {
          const overviewAlerts = overview.slots.alerts;
          overview.slots.alerts = snapshot => React.createElement(React.Fragment, null,
            typeof previousAlerts === 'function' ? previousAlerts(snapshot) : previousAlerts,
            overviewAlerts(snapshot));
        }
        composition = { ...composition, readers: { ...composition.readers, ...overview.readers },
          actions: { ...composition.actions, ...overview.actions }, slots: { ...composition.slots, ...overview.slots },
          headerCounts: composition.headerCounts || overview.headerCounts };
      }
      active?.dispose();
      liveMode = composition.liveMode || null;
      spaceRights = null;
      sectionFocus.request(composition.settingsSection, params.spaceId);
      const mount = ctx.mount;
      const target = document.createElement('div');
      target.className = 'hm-space-base-mount';
      if (composition.publicRoute) target.classList.add('hm-space-public-mount');
      container.replaceChildren(target);
      let controller;
      const slots = composition.slots || {};
      const update = snapshot => {
        if (!mount.isCurrent() || !target.isConnected) return;
        const info = snapshot.sections?.metadata?.data;
        if (Array.isArray(info?.session_actions) && info.space_id === params.spaceId) spaceRights = { spaceId: params.spaceId, actions: info.session_actions };
        publish({ mount: target, owner: mount, snapshot, slots, liveMode: composition.liveMode, settingsTree: composition.settingsTree, headerCounts: composition.headerCounts });
      };
      controller = createSpaceController({
        mount, spaceId: params.spaceId, route, callTool,
        onSelect: (next, navigation) => {
          // A plain Settings selection focuses no section. Historical administration
          // links above retain their own focus in a fresh mount/URL.
          if (next.tab === 'settings' && sectionFocus.get()?.spaceId !== params.spaceId) sectionFocus.request(null, params.spaceId);
          composition.onSelect?.(next, navigation);
        },
        identity: spaceSession, publish: update,
        breadcrumb, readers: composition.readers,
        actions: { back: { run: context => {
          if (!context.isCurrent()) return { status: 'stale' };
          location.hash = '#/spaces';
          return { status: 'ok' };
        } }, copy: { run: async context => {
          if (!context.isCurrent()) return { status: 'stale' };
          if (!navigator.clipboard?.writeText) return { status: 'unavailable' };
          await navigator.clipboard.writeText(context.identity.spaceId);
          return { status: 'ok' };
        } }, ...composition.actions },
      });
      active = controller;
      mount.signal.addEventListener('abort', () => {
        if (active !== controller) return;
        active = null;
        liveMode = null;
        publish(null);
      }, { once: true });
      // Live views pace their own reads (#2157): the TV and the Overview tab never also follow the Portal auto-refresh.
      refreshLoop?.register({ refresh: options => controller.refresh(options),
        canAuto: () => !composition.liveMode && controller.current() && controller.snapshot().route.tab !== 'overview' }, mount);
      if (refreshLoop?.state && !refreshLoop.state().available) {
        controller.dispose();
        const snapshot = controller.snapshot();
        publish({ mount: target, owner: mount, snapshot, liveMode: composition.liveMode, slots: { alerts: () => React.createElement(Banner, { status: 'warning', title: 'Refresh session unavailable' }, 'Sign out and sign in again.') } });
        return controller;
      }
      void controller.refresh().catch(() => {});
      return controller;
    },
    dispose() {
      if (active?.current()) refreshLoop?.clearRoute();
      active?.dispose(); active = null; liveMode = null; publish(null);
    },
  });
}
