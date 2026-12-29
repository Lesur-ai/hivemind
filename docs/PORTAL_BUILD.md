# Portal compiled-asset delivery

The React shell is served at `/`. During 1.7.x, `/admin` and `/admin/` return
`301 Location: /`; browsers preserve hash routes such as `/#/spaces` when
following the redirect. `/live` redirects into the Portal. Space headers open
Supervisor and TV Live Views through two shortcuts. The former
`admin.html` shell and `HIVEMIND_PORTAL_SHELL` selector are retired. If the
environment variable is still set, startup logs a warning and serves React.
Legacy views continue to run inside the React shell's island.

The component-delivery probe remains isolated and unavailable by default.
Explicitly set `HIVEMIND_PORTAL_PROBE=1` and restart a disposable qualification
instance to serve `/admin/portal-probe` and its probe-only assets. It owns no
session or transport; disabling it does not disable the default React shell.

## Reproducible consumer build

Local builds support Node 24.22.0 / npm 11.19.1; the pinned Docker build image
uses Node 26.13.1. Both must reproduce the frozen Portal output exactly.
The server image runs CPython 3.14.11 and contains no Node runtime.
From the repository root:

```sh
npm ci --ignore-scripts --no-audit --prefix frontend/portal
npm run check:drift --prefix frontend/portal
uv build
docker build -t hivemind-local .
```

No private registry, credentials, runtime npm fetch, CDN or remote font is
needed. The committed npm lock pins React 19.3.1, React DOM 19.3.1, scheduler,
Base UI 1.9.0, Floating UI and their transitive dependencies by version and
integrity. The build checks one installed and bundled React/React DOM/Base UI
copy. Only the compiled DS package is consumed; its private source, token
inputs, stories, tests and sourcemaps are never imported or exported.

The fixed qualified output contains `portal.js`, `portal.css`, `probe.html`,
`shell.js`, `shell-react.js`, `shell-ui.js`, `shell-runtime.js`, `shell-space.js`, `shell.css`,
`InstrumentSans.woff2`, `InstrumentSans-Italic.woff2`,
`THIRD_PARTY_NOTICES.txt` and `manifest.json`. The probe and the shell are two
isolated entries. The probe is a single script; the shell uses a fixed static
ESM graph with application, React, UI, bundler-runtime and Space composition modules (including the Space graph's d3 layout engines). Dynamic imports,
unlisted chunks and scripts exceeding 524288 bytes fail the build. Each entry
has one React/React DOM/Base UI copy; their font files must be identical. `npm run build` updates it;
`npm run check:drift` builds separately and refuses any byte or inventory
change. A new DS package is imported with one command (see below). The
runtime image has no Node executable.

Wheel and sdist contain all static assets. The sdist also retains the consumer
sources and compiled DS tarball so its frontend can be rebuilt. The container
rebuilds and compares the qualified assets at build time, then checks their
installed runtime paths with the probe disabled and enabled. Python serves
fixed names with `Cache-Control: no-cache` to permit revalidation; WOFF2 uses
`font/woff2`, JS `application/javascript`, CSS `text/css` and HTML `text/html`.
The app and WAF preserve `script-src 'self'` and `font-src 'self'`; no inline or
eval script permission is added.

## DS rights and provenance

The retained compiled package is `third_party/hivemind-ui/hivemind-ui.tgz`.
Its version, design-system `main` source commit, SHA256 and npm integrity live
only in [`provenance.json`](../third_party/hivemind-ui/provenance.json); the
build, the drift check, tests and packaging read them from there, so no path
or file names a version. The archive is the output of `npm ci`, `npm run build`
and `npm run verify:package` at that source.

Lesur.ai's standing grant (#1469, 2026-10-29) covers every archive built
from a commit on the design-system's protected `main`: merging a DS pull request is
the human authorization. The binding terms are in
[`DS-DISTRIBUTION-GRANT.txt`](../third_party/hivemind-ui/DS-DISTRIBUTION-GRANT.txt).
They cover use, incorporation, compiled modifications and redistribution with
Hivemind and derivatives, including the unchanged rebuild archive; they do
not authorize standalone registry distribution or publication of private DS
sources. The package's unchanged `UNLICENSED` field and Hivemind's Apache
license do not establish these rights.

### Importing a new DS version

A new design-system version is imported by one command in the private
engineering repository, from an archive built at a design-system `main`
commit: it checks the compiled-only package inventory, replaces the archive
and `provenance.json`, re-resolves only the DS entry of the npm lock and
rebuilds the Portal assets on the pinned Node 24.22.0 / npm 11.19.1
toolchain. Public exports receive the resulting tree.

## Qualification and maintenance

The Portal foundation workflow qualifies the actual staged public tree in an
isolated candidate fixture without publishing it: exact export inventory and
boundary audit, public npm install/rebuild, installed wheel/sdist paths, and
a built container served through production StaticFilesMiddleware and the
unmodified Coraza/Caddy WAF. Browser evidence covers 1440x900, 768x1024 and
390x844 in light/dark, normal/italic actual fonts, CSP/network failures,
keyboard/focus/body portals, 44px trigger targets, hostile/long text and the
labelled loading/empty/error/stale/partial/unauthorized illustrations. These
states are component witnesses, not new application behavior.

The main PR admission suite stays fixed. Complete browser regression runs the
single supported React shell through the existing nightly/RC workers (#1375).
Each worker keeps one npm install and the existing container deadline. Per-shard
collection and execution evidence records the React entry only.

New RC infrastructure requires this matrix explicitly; frozen infrastructure
and historical receipts retain their original pinned verifier and schema.
This change neither registers infrastructure nor qualifies a candidate.
Candidates predating #1375's named-project fixture contract keep their existing
pinned verifier until a separately reviewed line-scoped compatibility decision.
Browser payload repairs remain separate (#1355/PR #1360, #1364); missing dependencies or
known React failures remain failed/incomplete evidence. Authors supply focused changed-UI evidence. The Portal
export, installed-package, container and app/WAF browser campaign runs only
from the existing main nightly at 03:00 Europe/Paris or explicit manual
dispatch. It has no PR trigger and its jobs reject inherited PR events from
reusable callers. New screen journeys stay in this regression campaign under
the frozen PR contract in `WORKFLOW_ENGINEERING.md`, without another schedule
or duplicate Python suite. Its source-bound `result-portal` artifact records attempted browser
cases and disabled-probe/explicit-legacy responses. Observed failures join the nightly report;
missing or interrupted cases are reported as incomplete evidence, never as
passing tests. Exact-cut release qualification remains separate.

Dependabot runs in the upstream engineering repository, checks `frontend/portal`
weekly, and groups security updates. Public release repositories do not run it.
The Portal npm audit enforces all severities in the main nightly, manual Portal
runs and strict daily maintenance on main. Portal does not run on PRs to any
base branch. Future RC/release lines cut from main have no automatic Portal
campaign or npm audit; use manual `portal-foundation.yml` dispatch on the line
ref for that coverage. Other-line nightly dispatches do not call this workflow.
Existing Python audit and frozen-RC workflows retain their own policies.
Dated human exceptions use the existing
`.github/pip-audit-ignore.toml`, matched by exact package and advisory (at most
30 days). Invalid/expired exceptions and malformed audit evidence fail enforced
runs. Daily advisories use the existing security-issue lifecycle and are never
automatically closed. Existing Python audits and required CI are unchanged.
Trust-path changes follow the ordinary merge-request and adversarial-review
gates; the final-head/policy-digest visa was retired on 2026-10-29.

The shared exception file also feeds the pre-existing Python advisory-ID-only
ignore list. This delivery introduces no npm exception. Before adding an npm
waiver, qualify that cross-ecosystem interaction in a separately approved
correction; the npm package/advisory matching does not make Python ignores
package-scoped. This remains an explicit constraint outside this delivery.

The delivery harness exercises production Auth + Static middleware and the
unmodified WAF, rather than the complete storage-backed `create_app` stack.
Production also applies `ResponseLimitMiddleware`. Main's identity/access
integration retains its exact-path 768 KiB budget for `/static/portal/shell.js`;
ordinary API responses and other assets retain `RESPONSE_MAX_BYTES=524288`.
The complete Dashboard (#1199) uses the fixed static ESM graph above and its
consumer build enforces the stricter 512 KiB cap for every script, including
shell.js; it does not require increasing that upstream exception. Truncation
returns `x-response-truncated` and never qualifies an incomplete script.
Custom settings must be qualified against the full application stack; the
isolated harness alone does not prove those settings. See
[identity/access](AUTH17_PORTAL_ACCESS.md) for the prepared browser feature.
