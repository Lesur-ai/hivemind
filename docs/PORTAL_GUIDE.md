# Portal guide (standard stack)

This guide describes the Portal at `/` as shipped with the standard
authenticated stack. A person opens it by signing in with their own account,
a local Hivemind account or the organization's identity provider, and identity
work goes through **Identity and access**; see
[Portal identity and access](AUTH17_PORTAL_ACCESS.md). Agent access tokens are
for MCP clients and the CLI: they do not open the Portal.
The text below was previously part of the README and is kept here as the
operator reference for the shipped screens.

Open `/` and sign in. During 1.7.x, `/admin` and `/admin/` redirect here.
Each person sees the screens and actions their rights allow, and the server
checks every call. The Portal covers the shipped operator
workflow in seven areas: **Dashboard**, **Spaces**, **Space Detail**,
**Consolidation**, **Audit**, **Access**, and **Operator tools**.

Use it to inspect memory, manage space access, follow consolidation jobs, work
with backups, and run maintenance actions. A space's **Overview** follows the
space live in three columns: 24-hour indicators with Categories and Agents, the
Live feed of the 20 latest notes with agent and category filters, and the
Consolidation column with the running job, the next five queued jobs and the
last consolidation. It refreshes every few seconds while the browser tab is
visible, stops while it is hidden and shows **Paused** after three failed
refreshes. A value the server does not report is shown as "—", never as zero.
The TV icon beside the space title opens **TV mode**, which fits a 16:9 screen
without navigation and gives the full central column to the feed, with
statistics, the queue and the latest synthesis beside it.
Both use the current session's Space permissions. Old `/live?space=…` and
`#/spaces/<id>/live` bookmarks open the space's Overview.

Manual compaction is visible in **Consolidation → In progress** and
**Space → Activity**. It
shows the start time, an indeterminate running state and the latest final
result, including recovery warnings. The original `bank_compact` request still
waits for completion; dry runs and refused calls do not create jobs. Tracking
uses bounded server memory and is cleared by a restart. The latest manual job
per space is separate from the consolidation queue and its automatic compaction.

The Dashboard opens on the most recently consolidated spaces (up to 12, sized
to the screen) with their lifetime totals, then the statistics of their
activity. Operations are listed in each space's **Activity** tab; the Home
and Analytics drill-downs open the Activity of their space, and are offered
only when that space is known. Administrators find the service diagnostics in
**Operator tools → Configuration**. Empty states take one line.
Auto-refresh keeps following those spaces while idle; new spaces appear after a
manual refresh. Notes are read in each space's **Short** tab or in its **Live View**.

A space's tabs are **Overview**, **Short**, **Mid**, **Long**, **Documents**,
**Activity**, **Access** (when offered) and **Settings**; an old link to Memory opens Short, Mid or Long.
The SHORT, MID and LONG counts stay in the header on every tab. When a refresh
fails while values are on screen, a quiet "Refresh failed · values from HH:MM"
beside the title gives the time of those values; the red banner appears only
when the page has nothing to show or access is refused.

In **Space → Short**, SHORT shows pending notes grouped by your browser's
local day. Apply agent, category or **Since…** filters explicitly; auto-refresh
keeps the applied filters while you edit their inputs. **Space → Mid** lists every bank
file as a tab and updates the selected file without resetting your reading
position. File modification, last consolidation and last refresh have separate
timestamps.

**Space → Long memory** has five separate panels: **Overview**, **Ontology**,
**Documents**, **Ingestion jobs** and **Graph**. Browse available ontology YAML
and validate it without changing the configured ontology. Filter documents and
load their content explicitly. Follow ingestion jobs with optional Auto-refresh
and request cancellation after confirmation. Graph shows a bounded snapshot
(up to 160 nodes and 320 edges), with local search and selection. Each panel
loads only its own data through the existing APIs; LONG remains derived memory.

Inside a space, use **Short**, **Mid**, **Consolidation**, **Long memory**,
**Rules**, **Access**, **Backups** and **Maintenance**. **Settings → Backups**
summarizes the space's backups; **View backups** opens their list in a drawer
with details, download and deletion. A backup never overwrites an existing
space: its **Danger zone** explains the path. Deployment operators restore a
deleted space from **Create space → Start from → A backup of a deleted space**
(find its backups by ID, choose one, type the ID), or import a complete archive
from **Create space → Start from → A complete archive**; the wizard follows
the import status. **Operator tools**
(Configuration, Maintenance) are shown to deployment operators only; Manage on
a space does not grant them. Permission-dependent
tabs remain hidden when unavailable; **Global audit** opens the instance audit.
Older Space links continue to work. The top bar reads the shared Core service
heartbeat automatically every 30 seconds, independently of optional view-data
refresh, and shows the last server check. Hover or keyboard focus opens its
read-only preview without a request: Storage, Chat and Embedding availability,
check latencies, and safe model/provider details with embedding dimensions
where existing access allows them. Anonymous health omits model identities.
Expired, failed or unavailable checks never retain green. Check services and
its manual dialog are retired. The navigation footer shows the instance
address and version.
The shared **Auto-refresh** control is off by default and offers 15/30/60 seconds
on views integrated with it. Existing views keep their current refresh behaviour
until their Portal integration. Only this preference is stored in the browser;
signing out disables it.

In **Access**, create a token, save its one-time secret, grant access to the
selected spaces, then copy the Codex or Claude Code configuration. Enter the
MCP URL reachable from the client's machine; the configuration references
`HIVEMIND_TOKEN` and never includes the secret. A failed grant can be retried
without repeating successful grants or creating another token. **Done** and
