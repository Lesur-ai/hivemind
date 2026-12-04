import React from 'react';
import { createRoot } from 'react-dom/client';
import '@lesur-ai/hivemind-ui/styles-external.css';
import './shell.css';
// Screen rules must refine the shared shell styles in the shipped cascade.
import './space.css';
import { host } from './legacy.js';
import { logout, meshIsAvailable, renderIdentityBlock, showLogin, wipeSession } from './session.js';
import { CliLogin } from './CliLogin.jsx';
import { FirstOperatorPage } from './FirstOperatorPage.jsx';
import { OAuthLocalLogin } from './OAuthLocalLogin.jsx';
import { PortalShell } from './PortalShell.jsx';
import { completeProviderWindow } from './stepUp.js';

// One bootstrap per document (#1196, ADMIN_LEGACY_HOST.md §2): the React
// shell runs only if it wins `react-shell`; otherwise it wires nothing.
const root = document.getElementById('portalShellRoot');
const loginRoot = document.getElementById('loginOverlay');
if (completeProviderWindow()) {
  if (loginRoot) loginRoot.textContent = 'Return to the original Hivemind window to continue.';
  window.close();
} else if (host && root && loginRoot && host.selectBootstrap('react-shell')) {
  // Shell globals other scripts consume (free-global inventory): the
  // current-session 401 path of admin-api.js and views-space-detail.js.
  window.showLogin = showLogin;
  window.renderIdentityBlock = renderIdentityBlock;
  window.meshIsAvailable = meshIsAvailable;
  // Not consumed by another script; kept with the old shell's names for the
  // existing oracles that drive them directly.
  window.wipeSession = wipeSession;
  window.doLogout = logout;
  const fragment = window.location.hash;
  // The operator's page is its own document (#3323): typing its address, or leaving it, in a tab that holds the
  // other one starts that one instead of leaving a shell that does not know the route.
  window.addEventListener('hashchange', () => {
    if ((window.location.hash === '#/first-operator') !== (fragment === '#/first-operator')) window.location.reload();
  });
  const oauthLocalPrefix = '#/oauth-local-login/';
  const cliRequest = /^#\/cli-login\/([A-Za-z0-9_-]{32})$/.exec(fragment);
  if (fragment.startsWith(oauthLocalPrefix)) {
    createRoot(loginRoot).render(<OAuthLocalLogin continuation={fragment.slice(oauthLocalPrefix.length)} />);
  } else if (cliRequest) {
    loginRoot.classList.add('hidden');
    root.inert = false;
    document.body.classList.add('hm-cli-page');
    createRoot(root).render(<CliLogin requestId={cliRequest[1]} />);
  } else if (fragment === '#/first-operator') {
    // The deployment operator's own page: no session, no shell, no destination remembered (#3323).
    loginRoot.classList.add('hidden');
    root.inert = false;
    document.body.classList.add('hm-cli-page');
    createRoot(root).render(<FirstOperatorPage />);
  } else createRoot(root).render(<PortalShell loginRoot={loginRoot} />);
} else if (loginRoot) {
  loginRoot.textContent = 'The Portal could not start. Reload the page.';
}
