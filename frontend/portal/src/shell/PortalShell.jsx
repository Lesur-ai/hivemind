import React, { memo, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import {
  ToastProvider, AppShell, Avatar, Badge, Banner, BrainIcon, Breadcrumb, Button, CodeBlock, Checkbox, Select, BookmarkSimpleIcon, DatabaseIcon, FileTextIcon, FolderIcon, GearSixIcon, GraphIcon, HouseIcon, Link, Lozenge, ArrowUpRightIcon, UserIcon, Sidebar, SidebarGroup, SidebarItem, SidebarTrigger, EmptyState, Spinner, Tab, Tabs, TabsList, Dialog, DialogClose,
} from '@lesur-ai/hivemind-ui';
import { MeshJoin } from './MeshJoin.jsx';
import { MeshWorkspace } from './MeshWorkspace.jsx';
import { HumanLogin } from './HumanLogin.jsx';
import { focusLoginInputBand } from './LocalLogin.jsx';
import { StepUpDialog } from './StepUpDialog.jsx';
import { IdentityScreen } from './IdentityScreens.jsx';
import { TenantMenu } from './Tenants.jsx';
import { DashboardFeedback } from './DashboardFeedback.jsx';
import { ServiceHealth } from './ServiceHealth.jsx';
import { DashboardView } from './DashboardView.jsx';
import { AuditView } from './AuditView.jsx';
import { ConsolidationPage } from './ConsolidationView.jsx';
import { ConfigurationView } from './ConfigurationView.jsx';
import { MaintenanceEntry } from './BackupsView.jsx';
import { RegionBoundary, SpacesView } from './SpacesView.jsx';
import { SpaceDetails, SpaceState } from './SpaceView.jsx';
import { SpaceFrame as SpaceBaseFrame } from './space-base/SpaceFrame.jsx';
import { SpaceLiveView } from './space-base/SpaceLiveView.jsx';
import {
  activeNav, configureRefresh, focusSignIn, logout,
  navigation, readOnly, refreshNow, consolidationPageVisible, selectSpaceTab, setTheme, spaceFrameVisible,
  spacesViewVisible, start, store, takeSpaceTabFocus, watchIslandWidth,
  spaceBaseVisible, identityViewVisible, auditViewVisible, isBrowserSession,
} from './session.js';

// Catalog glyphs only (pinned DS); the icon rail needs one per destination.
const ICONS = {
  dashboard: HouseIcon, spaces: FolderIcon, consolidation: GraphIcon, audit: FileTextIcon,
  account: UserIcon, identity: BookmarkSimpleIcon, tenants: DatabaseIcon, 'memory-operations': BrainIcon, mesh: ArrowUpRightIcon, analytics: GraphIcon, maintenance: GearSixIcon, configuration: GearSixIcon,
};
const LOZENGE = { ok: 'success', warn: 'warning', error: 'danger', neutral: 'neutral' };
// Routes whose whole presentation is the design system (#1199, #1197 recovery,
// #1682, Audit #1482): their island takes the DS surface and the header its DS controls.
const DS_SCREENS = { dashboard: 'dashboard', analytics: 'dashboard', spaces: 'spaces', 'space-detail': 'space', account: 'access', identity: 'access', tenants: 'access', 'memory-operations': 'access', audit: 'access', configuration: 'configuration' };
const dsScreen = route => Object.hasOwn(DS_SCREENS, route.view) ? DS_SCREENS[route.view] : '';
// <html data-hm-screen> and the island surface; Mesh (Join #1206, workspace #1875) keeps its own.
// The Consolidation screen (#1198) shares the Dashboard's DS chrome mode.
const MESH_VIEWS = new Set(['mesh', 'mesh-detail', 'mesh-join']);
const screenOf = route => MESH_VIEWS.has(route.view) ? 'mesh-join' : route.view === 'consolidation' ? 'dashboard' : route.view === 'operator' ? 'backups' : dsScreen(route);

function useShellState() {
  return useSyncExternalStore(store.subscribe, store.get);
}

function NavItem({ item, active }) {
  // The legacy hooks (`data-nav`, `aria-current`) stay on the link itself.
  return <SidebarItem icon={ICONS[item.name]} active={active}
    render={<a className="hm-shell-nav-target" href={item.href} data-nav={item.name} aria-label={item.label} />}>{item.label}</SidebarItem>;
}

function Identity({ identity }) {
  const logoutButton = <span className="hm-hit">
    <Button id="logoutBtn" variant="ghost" size="sm" onClick={() => { void logout(); }}>Sign out</Button>
  </span>;
  // Empty between a session wipe and the next authenticated boot (§3.1.4).
  if (identity === null) return <div id="identityBlock" className="hm-shell-identity" />;
  if (identity?.caller_kind === 'local_declared') return <div id="identityBlock" className="hm-shell-identity">
    <span className="identity-name">{identity.declared_agent}</span>
    <div className="hm-shell-chips"><Badge>Declared attribution</Badge><Badge>Common local access</Badge></div>
  </div>;
  if (!identity || !identity.client_name) {
    return <div id="identityBlock" className="hm-shell-identity">
      <p className="hm-shell-muted">Identity unavailable.</p>{logoutButton}
    </div>;
  }
  if (isBrowserSession(identity)) {
    // Capabilities come from the session's current rights.
    // #2191: the person as the DS Sidebar footer shows one (decorative Avatar beside the name), from the same name as
    // their avatar in the Tenants screen's member list.
    return <div id="identityBlock" className="hm-shell-identity">
      <div className="hm-shell-identity-row">
        <span className="hm-shell-person"><Avatar name={identity.display_name || identity.client_name} size="sm" decorative />
          <span className="identity-name" title={identity.client_name}>{identity.client_name}</span></span>
        {logoutButton}
      </div>
      {/* #2191: the session's tenant, and the switch to another one, under the person's name (store mode only). */}
      <TenantMenu identity={identity} />
      <div className="hm-shell-chips">
        <Badge>{identity.operator_scope === 'deployment_operator' ? 'Operator' : 'User'}</Badge>
        {identity.session_unconfirmed && <p role="status" className="hm-shell-muted">Connection unavailable. Your sign-in has not been checked. Retry when connected.</p>}
      </div>
    </div>;
  }
  const permissions = Array.isArray(identity.permissions) ? identity.permissions : [];
  const spaces = identity.allowed_spaces;
  const scope = permissions.includes('admin') || (Array.isArray(spaces) && spaces.includes('*'))
    ? 'All spaces' : Array.isArray(spaces) ? `${spaces.length} ${spaces.length === 1 ? 'space' : 'spaces'}` : 'Scope unavailable';
  const expiry = identity.expires_at ? window.fmtTimestamp(identity.expires_at) : null;
  return <div id="identityBlock" className="hm-shell-identity">
    <div className="hm-shell-identity-row">
      <span className="identity-name" title={identity.client_name}>{identity.client_name}</span>
      {logoutButton}
    </div>
    <div className="hm-shell-chips">
      <Badge>{String(identity.auth_type || 'unknown')}</Badge>
      {permissions.map(permission => <Badge key={String(permission)} color="blue">{String(permission)}</Badge>)}
      <Badge color="teal">{scope}</Badge>
      {expiry ? <span title={expiry.title}><Badge color="orange">{`expires ${[expiry.text, expiry.zone].filter(Boolean).join(' ')}`}</Badge></span> : null}
    </div>
  </div>;
}

// The product wordmark follows BRAND_IDENTITY §§5–6; UI text stays Instrument Sans.
function Brand({ theme, large = false }) {
  const suffix = theme === 'dark' ? '-dark' : '';
  const mark = large ? `hivemind-mark${suffix}.svg` : `hivemind-mark-32${suffix}.svg`;
  const size = large ? 56 : 32;
  return <><img src={`/static/img/${mark}`} alt="" height={size} width={size} />
    <span className="hm-shell-wordmark">hivemind</span></>;
}

function Navigation({ state }) {
  const nav = navigation(state);
  const active = activeNav(state.route);
  return <Sidebar aria-label="Primary" closeLabel="Close menu"
    header={<a className="hm-shell-brand" href="#/dashboard" aria-label="hivemind">
      <Brand theme={state.theme} />
    </a>}
    /* The icon rail shows the mark alone in place of the folded header (DS 0.30.0, #2288). */
    railHeader={<a className="hm-shell-rail-brand" href="#/dashboard" aria-label="hivemind">
      <img src={`/static/img/hivemind-mark-32${state.theme === 'dark' ? '-dark' : ''}.svg`} alt="" height={32} width={32} />
    </a>}
    footer={<div className="hm-shell-footer">
      <Identity identity={state.identity} />
      <p className="hm-shell-instance" aria-label="Instance and version">
        <span id="portalOrigin" className="hm-shell-code">{location.origin}</span>
        <span id="headerVersion" className="hm-shell-code">{state.version}</span>
      </p>
    </div>}>
    {/* Old-shell hooks around the DS groups (display: contents). */}
    <div id="sidebar" className="sidebar hm-shell-nav">
      <div id="sidebarNav" className="hm-shell-nav">
        <SidebarGroup>
          {nav.primary.map(item => <NavItem key={item.name} item={item} active={active === item.name} />)}
        </SidebarGroup>
      </div>
      {nav.operator.length ? <div id="sidebarOperatorGroup" className="hm-shell-nav">
        <div id="sidebarNavOperator" className="hm-shell-nav">
          <SidebarGroup label="Operator tools">
            {nav.operator.map(item => <NavItem key={item.name} item={item} active={active === item.name} />)}
          </SidebarGroup>
        </div>
      </div> : null}
    </div>
  </Sidebar>;
}

function Health({ health }) {
  if (health.checking && !health.pills) return <span id="portalHealth" className="hm-shell-health" role="status">Checking services…</span>;
  if (!health.pills) return <span id="portalHealth" className="hm-shell-health" role="status">Waiting for first check</span>;
  return <span id="portalHealth" className="hm-shell-health" role="status">
    {health.pills.map(pill => <Lozenge key={pill.label} status={LOZENGE[pill.severity] || 'neutral'}>{pill.label}</Lozenge>)}
    {/* Service-check time only: the page data time is the "Updated" text beside Refresh (#1966). */}
    <span className="hm-shell-muted">{health.checkedAt ? `Services checked ${health.checkedAt}` : 'Waiting for first check'}</span>
  </span>;
}

function Header({ state }) {
  const nav = navigation(state);
  const { refresh } = state;
  const dark = state.theme === 'dark';
  return <div className="hm-shell-header-context">
    {window.deploymentIsLocal() ? <LocalModeNotice /> : null}
    <div id="portalTopbar" className="hm-shell-topbar" aria-label="Service health and refresh" role="group">
    {/* `#sidebarMenuToggle`: the old shell's drawer-control hook for the oracles. */}
    <span id="sidebarMenuToggle" className="hm-hit"><SidebarTrigger label="Menu" /></span>
    {spaceBaseVisible(state) && state.breadcrumb ? <div id="portalTopbarCrumbs">
      <Breadcrumb items={[{ label: 'Spaces', href: '#/spaces' }, { label: state.breadcrumb.label }]} />
    </div> : null}
    <div className="hm-shell-status">
      <ServiceHealth health={state.health} trigger={<Button id="portalHealthDetails" aria-labelledby="portalHealth portalHealthDetailsLabel" variant="ghost" size="sm"><Health health={state.health} /><span id="portalHealthDetailsLabel" className="hm-shell-sr">Service health details</span></Button>} />
      {/* The browser facade's read tier does not describe native Space access. */}
      {!isBrowserSession(state.identity) && readOnly() ? <span id="portalReadOnlyBadge" title="Token permissions">
        <Lozenge status="information">{Array.isArray(state.identity?.permissions) && state.identity.permissions.includes('read') ? 'Read only' : 'Token access unknown'}</Lozenge>
      </span> : null}
    </div>
    <div className="hm-shell-controls">
      <Button id="portalRefresh" variant="secondary" size="sm" disabled={refresh.disabled} onClick={refreshNow}>
        {refresh.busy ? 'Refreshing…' : 'Refresh'}
      </Button>
      {/* Present but hidden until the current view is eligible, as in the old shell.
          One presentation on every route: the accepted Dashboard's DS controls. */}
      <span id="portalAutoControl" className="hm-shell-secondary" hidden={!refresh.eligible}>
        <Checkbox label="Auto-refresh" checked={refresh.enabled}
          onCheckedChange={enabled => configureRefresh({ enabled })} />
      </span>
      <span id="portalIntervalControl" className="hm-shell-secondary" hidden={!refresh.eligible}>
        <Select aria-label="Refresh interval" name="refresh-interval" value={String(refresh.intervalSeconds)}
          options={[15, 30, 60].map(value => ({ value: String(value), label: `${value} s` }))}
          onValueChange={value => { if (value !== null) configureRefresh({ intervalSeconds: Number(value) }); }} />
      </span>
      <span id="portalFreshness" className="hm-shell-muted" role="status">{refresh.freshness}</span>
      <Button className="hm-shell-secondary" variant="secondary" aria-pressed={dark} onClick={() => setTheme(dark ? 'light' : 'dark')}>Dark theme</Button>
    </div>
  </div></div>;
}

function LocalModeNotice() {
  const [open, setOpen] = useState(false);
  const [unavailable, setUnavailable] = useState(() => window.localUnavailableMessage());
  useEffect(() => {
    const update = () => setUnavailable(window.localUnavailableMessage());
    document.addEventListener('portal:local-unavailable', update);
    return () => document.removeEventListener('portal:local-unavailable', update);
  }, []);
  const endpoint = location.origin + '/mcp';
  return <div className="hm-local-notice">
    <Banner status="warning" title="Local mode — no authentication">
      All local programs and OS users share access to common spaces. Declarations provide attribution,
      with no user or agent confidentiality. IAM, personal spaces and personal publication are unavailable.
      {unavailable ? <p role="status">{unavailable}</p> : null}
    </Banner>
    <span className="hm-hit"><Button variant="secondary" size="sm" onClick={() => setOpen(true)}>Connect Claude Code or Codex</Button></span>
    <Dialog open={open} onOpenChange={setOpen} title="Connect local agents" description="Use the same local MCP URL in Claude Code and Codex.">
      <p>Use only this URL. No login, token, OAuth, bootstrap key or credential helper is needed.</p>
      <CodeBlock className="hm-local-connect-code" code={endpoint} label="Local MCP URL" language="text" wrap />
      <p>Optional declaration header (1–64 ASCII letters, digits, dots, underscores or hyphens):</p>
      <CodeBlock className="hm-local-connect-code" code={'X-Hivemind-Agent: claude-code\nX-Hivemind-Agent: codex'} label="Optional attribution examples" language="text" wrap />
      <p>Choose one declaration per client. Without a header, attribution is the shared name <strong>local</strong>.
        Any program can reuse any declaration; it grants no additional access.</p>
      <DialogClose render={<Button variant="secondary" />}>Close</DialogClose>
    </Dialog>
  </div>;
}

// The Space frame (#1197): breadcrumb, name, counts, status, details, the
// fail-closed alert and the section tabs of the current space, rendered into
// the empty container Space Detail puts first in its body, so it keeps the old
// frame's place and focus order. Tabs activate manually (Base UI default); each
// one is the section's route. Since the #1197 recovery it follows the shell
// theme and also draws the loading, not found, unreadable and invalid states.
// `.sd-space-tab` (display: contents) is the old frame's hook for the oracles.
function SpaceFrame({ frame }) {
  const root = useRef(null);
  const ready = frame.state === 'ready' || (frame.state === 'loading' && frame.sections);
  const sections = ready && frame.sections ? frame.sections : [];
  useLayoutEffect(() => {
    if (frame.state !== 'ready' || !takeSpaceTabFocus(frame.tab)) return;
    const tab = root.current && root.current.querySelector('[role="tab"][aria-selected="true"]');
    if (tab) tab.focus();
  }, [frame]);
  const counts = frame.counts;
  const count = value => (Number.isSafeInteger(value) ? String(value) : '—');
  return <div id="portalSpaceFrame" ref={root} className="hm-space-frame" data-space-presentation="design-system">
    <div className="hm-space-frame-line">
      {/* The current crumb names the page for assistive technology; the h1
          shows it, as in the old frame. */}
      <Breadcrumb items={[{ label: 'Spaces', href: '#/spaces' }, { label: <span className="hm-shell-sr">{frame.spaceId}</span> }]} />
      <h1 className="hm-space-frame-name" aria-label={`Space ${frame.spaceId}`}>{frame.spaceId}</h1>
      {ready && counts ? <p id="sdFrameCounts" className="hm-space-frame-counts">
        {`${count(counts.notes)} notes · ${count(counts.files)} bank files`}
      </p> : null}
      {ready && frame.status ? <span id="sdFrameStatus" className="hm-space-frame-status">
        <Lozenge status={LOZENGE[frame.status.severity] || 'neutral'}>{frame.status.label}</Lozenge>
        {frame.status.helper ? <span className="hm-shell-muted">{frame.status.helper}</span> : null}
      </span> : null}
      {/* Keep adjacent action targets on one line when metadata wraps. Open
          details still take their full-width row through display: contents. */}
      <div className="hm-space-frame-actions">
        {ready && frame.details ? <RegionBoundary reset={frame}><SpaceDetails details={frame.details} /></RegionBoundary> : null}
        {ready && frame.auditLink ? <Link href="#/audit" variant="standalone" className="hm-space-frame-audit">Global audit</Link> : null}
      </div>
    </div>
    {/* Fail-closed state stays outside the details disclosure. */}
    {ready ? <div id="sdFrameAlert">{frame.alert
      ? <Banner status="danger" title={frame.alert.title} announce>{frame.alert.copy}</Banner> : null}</div> : null}
    {sections.length ? <Tabs value={frame.tab} onValueChange={selectSpaceTab}>
      <TabsList aria-label="Space sections">
        {sections.map(section => <span key={section.tab} className="sd-space-tab"><Tab value={section.tab}>{section.label}</Tab></span>)}
      </TabsList>
    </Tabs> : null}
    <SpaceState frame={frame} />
  </div>;
}

// The legacy island: the host's hash router renders every legacy route into
// #content. React renders no children here and never re-renders it. Routes
// drawn entirely from DS components (Dashboard, Consolidation, Spaces, Identity) take
// the DS surface instead of the legacy palette.
const LegacyIsland = memo(function LegacyIsland({ screen }) {
  const island = useRef(null);
  useEffect(() => watchIslandWidth(island.current), []);
  const surface = { dashboard: ' hm-dashboard-island', 'mesh-join': ' hm-mesh-island', spaces: ' hm-ds-island', space: ' hm-ds-island', access: ' hm-dashboard-island', configuration:' hm-config-island', backups:' hm-ds-island' }[screen] || '';
  return <div ref={island} className={`hm-legacy-island${surface}${screen === 'space' ? ' hm-space-island' : ''}`} data-hm-island={screen || undefined}><div id="content" className="content" tabIndex={-1} /></div>;
});

// #3123: people sign in with their own account; agent access tokens are for MCP
// clients and the CLI and cannot open a Portal session, so the card has no token form.
function Login({ state }) {
  const [humanIdentity, setHumanIdentity] = useState(false);
  const { login: view } = state;
  useEffect(() => { if (view.visible) focusSignIn(); }, [view.visible, state.sessionKey]);
  if (window.deploymentIsLocal()) return state.login.visible
    ? <div className="hm-shell-login-panel"><Banner status="warning" title="Local service unavailable">{view.error}</Banner>
      <Button onClick={() => location.reload()}>Reload</Button></div> : null;
  return <div className="hm-shell-login-panel" tabIndex={-1} onPointerDown={focusLoginInputBand}>
    <div className="hm-shell-login-brand">
      <Brand theme={state.theme} large />
    </div>
    <h2 id="loginTitle" className="hm-shell-login-title">Portal</h2>
    <p className="hm-shell-muted">Your shared memory, in one place.</p>
    <HumanLogin onIdentity={setHumanIdentity} generation={state.humanEpoch} />
    {/* A failed or unconfirmed sign-out must still be seen while an identity is shown. */}
    {humanIdentity && view.error && <Banner status="danger" title="Sign-out" announce>{view.error}</Banner>}
    {!humanIdentity && <p id="loginError" className="hm-shell-error" role="alert">{view.error}</p>}
    {/* The shell's own pending step (signing out, opening the Portal after a local sign-in). */}
    <p id="loginStatus" className="hm-shell-muted" role="status">
      {view.pending ? <><Spinner decorative size="sm" /> {view.label}</> : null}
    </p>
    <p className="hm-shell-login-footer"><span id="loginVersion" className="hm-shell-code">{state.version}</span></p>
  </div>;
}

// Like the old shell (contract §2.6), the sidebar leaves its full width to the
// content below 1024px: an icon rail there, expanded above, re-derived when the
// viewport crosses that width; the trigger still toggles it.
const WIDE = '(min-width: 1024px)';

function useWideSidebar() {
  const [open, setOpen] = useState(() => matchMedia(WIDE).matches);
  useEffect(() => {
    const query = matchMedia(WIDE);
    const follow = () => setOpen(query.matches);
    query.addEventListener('change', follow);
    return () => query.removeEventListener('change', follow);
  }, []);
  return [open, setOpen];
}

// The DS opens the sidebar in a Drawer below 48rem and keeps that open state
// across the breakpoint: Menu stayed expanded in the wide layout and the drawer
// reopened by itself on the way back (#1629). Leaving the narrow layout closes
// the drawer first and hands focus to the current destination, which the wide
// sidebar shows in its place. A layout effect subscribes before the DS does, so
// this runs while the drawer is still mounted.
const DS_NARROW = '(max-width: 47.99rem)';

function useDrawerBreakpoint() {
  useLayoutEffect(() => {
    const query = matchMedia(DS_NARROW);
    const leave = () => {
      if (query.matches) return;
      // Only the navigation drawer (the one holding the DS sidebar): inspector drawers support the wide layout.
      const close = document.querySelector('[data-slot="drawer-popup"]:has([data-slot="sidebar"]) [data-slot="drawer-header"] button');
      if (!close) return;
      close.click();
      requestAnimationFrame(() => document.querySelector('[data-slot="sidebar"] a[aria-current="page"]')?.focus());
    };
    query.addEventListener('change', leave);
    return () => query.removeEventListener('change', leave);
  }, []);
}

export function PortalShell({ loginRoot }) {
  const state = useShellState();
  const [sidebarOpen, setSidebarOpen] = useWideSidebar();
  const live = spaceBaseVisible(state) && state.spaceBase.liveMode;
  const screen = state.routeFailure ? 'dashboard' : spaceBaseVisible(state) ? 'space' : screenOf(state.route);
  useDrawerBreakpoint();
  useLayoutEffect(() => {
    document.documentElement.dataset.hmScreen = !state.login.visible ? screen : '';
    return () => { delete document.documentElement.dataset.hmScreen; };
  }, [screen, state.login.visible]);
  useEffect(() => { start(); }, []);
  return <>
    {createPortal(<Login state={state} />, loginRoot)}
    <ToastProvider key={`dashboard-feedback-${state.sessionKey}`} closeLabel="Dismiss"><DashboardFeedback state={state} /></ToastProvider>
    {/* One step-up prompt for every guarded action (#1665); a new session is a new element. */}
    <StepUpDialog key={`step-up-${state.sessionKey}-${state.identity?.session_id ?? ''}`} identity={state.identity} />
    <AppShell key={state.sessionKey} className={live ? "hm-shell-chrome hm-shell-live" : "hm-shell-chrome"} sidebar={live ? null : <Navigation state={state} />}
      sidebarOpen={!live && sidebarOpen} onSidebarOpenChange={setSidebarOpen}
      header={live ? null : <Header state={state} />} skipLinkLabel="Skip to main content">
      {!live && !state.login.visible && state.identity?.operator_sign_in_required && <div className="hm-operator-sign-in-notice">
        <Banner status="information" title="Operator access is ready" announce>
          Sign out and sign in again to activate your operator access.
        </Banner>
      </div>}
      <LegacyIsland key="legacy-island" screen={screen} />
      {state.routeFailure?.mount?.isConnected && !state.login.visible
        ? createPortal(<Banner status={state.routeFailure.status} title={state.routeFailure.title} announce>{String(state.routeFailure.message || '')}</Banner>, state.routeFailure.mount)
        : null}
      {spaceBaseVisible(state) ? createPortal(<RegionBoundary reset={state.spaceBase.owner}>
        {live ? <SpaceLiveView key={state.spaceBase.snapshot.identity.epoch} view={state.spaceBase} health={state.health} />
          : <SpaceBaseFrame snapshot={state.spaceBase.snapshot} slots={state.spaceBase.slots} settingsTree={state.spaceBase.settingsTree}
          headerCounts={state.spaceBase.headerCounts} browserSession={isBrowserSession(state.identity)} />}
      </RegionBoundary>, state.spaceBase.mount) : null}
      {state.route.view === 'operator' && state.route.params.tab === 'maintenance' && state.maintenanceView?.mount?.isConnected
        ? createPortal(<MaintenanceEntry key={`${state.sessionKey}:${state.maintenanceView.epoch}`} view={state.maintenanceView} />, state.maintenanceView.mount) : null}
      {state.route.view === 'configuration' && state.configurationView?.mount?.isConnected
        ? createPortal(<ConfigurationView view={state.configurationView} />, state.configurationView.mount) : null}
      {state.dashboardView?.mount.isConnected
        ? createPortal(<DashboardView view={state.dashboardView} identity={state.identity} />, state.dashboardView.mount) : null}
      {consolidationPageVisible(state)
        ? createPortal(<ConsolidationPage page={state.consolidationPage} />, state.consolidationPage.mount) : null}
      {spacesViewVisible(state) ? createPortal(<RegionBoundary reset={state.spacesView}><SpacesView view={state.spacesView} /></RegionBoundary>, state.spacesView.mount) : null}
      {identityViewVisible(state)
        ? createPortal(<RegionBoundary reset={state.identityView}><IdentityScreen view={state.identityView} sessionKey={state.sessionKey} generation={state.humanEpoch} /></RegionBoundary>, state.identityView.mount, `identity-${state.identityView.scope}`)
        : null}
      {auditViewVisible(state)
        ? createPortal(<RegionBoundary reset={state.auditView}><AuditView view={state.auditView} /></RegionBoundary>, state.auditView.mount)
        : null}
      {state.meshJoin?.mount.isConnected
        ? createPortal(<MeshJoin view={state.meshJoin} />, state.meshJoin.mount)
        : null}
      {(state.route.view === 'mesh' || state.route.view === 'mesh-detail') && state.meshWorkspace?.mount?.isConnected
        ? createPortal(<RegionBoundary reset={state.meshWorkspace}><MeshWorkspace view={state.meshWorkspace} /></RegionBoundary>, state.meshWorkspace.mount)
        : null}
      {spaceFrameVisible(state)
        ? createPortal(<SpaceFrame frame={state.spaceFrame} />, state.spaceFrame.mount, `space-frame-${state.spaceFrame.mountKey}`)
        : null}

    </AppShell>
  </>;
}
