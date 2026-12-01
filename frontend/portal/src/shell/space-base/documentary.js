// The documentary memory (documents ingested into LONG, origin `document`) as the
// Space composition observes it. The Overview already reads its LONG status on every
// tab (`overviewAlerts`, a plain `graph_status`); this is the single place that
// turns that read into the facts the UI needs, so no surface issues an extra request
// just to learn whether a documentary graph exists. Display only: nothing here
// decides memory, audit, recovery or permission questions.
import { VAULT_READER, knownCount } from './contracts.js';

const usable = status => ['ready', 'partial', 'loading'].includes(status);

/**
 * The documentary `graph_status` observation, or null. A composition without the
 * Overview reads it through its own graph section, only while that one is documentary.
 * An archive-shaped answer is never mistaken for it.
 */
export function documentaryGraph(snapshot) {
  const alerts = snapshot?.sections.overviewAlerts;
  if (alerts) {
    // While the Overview read is still running, the answer it already published (this pass, fenced like any read)
    // is the observation: the status of LONG must not wait for unrelated pending-capture and failed-job reads.
    const early = snapshot.observed && Object.hasOwn(snapshot.observed, 'documentary') ? snapshot.observed.documentary : undefined;
    const graph = alerts.status === 'loading' && early !== undefined ? early
      : usable(alerts.status) ? alerts.data?.graph ?? null : null;
    return graph && graph.archive !== true ? graph : null;
  }
  const graph = snapshot?.sections.graph;
  return !snapshot?.graphArchive && ['ready', 'partial'].includes(graph?.status) && graph.data?.archive !== true ? graph.data : null;
}

export const documentaryReadable = graph => graph?.connected === true && graph.reachable !== false;

/** Documents indexed in the documentary memory; unknown stays null, never 0. */
export function documentaryCount(snapshot) {
  const graph = documentaryGraph(snapshot);
  return documentaryReadable(graph) ? knownCount(graph.graph_stats?.document_count) : null;
}

/**
 * Entities in the Memory Vault graph (the MID archive graph), from the header's Memory Vault graph read, which no
 * other Overview read holds up. The header counts what the Vault knows, not how many archives it keeps (Product
 * Designer, 2026-11-17). A Vault never created knows nothing yet (0); unknown, unreachable, or kept from a failed
 * refresh stays null, never 0.
 */
export function vaultCount(snapshot) {
  // A failed refresh keeps the previous answer as unconfirmed data: it is no current count.
  const section = snapshot?.sections[VAULT_READER];
  if (!usable(section?.status) || section.unconfirmed === true) return null;
  const vault = section.data;
  if (!vault || vault.archive !== true) return null;
  if (vault.connected === false && vault.reason === 'archive_not_configured') return 0;
  return vault.connected === true && vault.reachable !== false ? knownCount(vault.graph_stats?.entity_count) : null;
}

/** True only on a strict positive reading. */
export const documentaryExists = graph => documentaryReadable(graph) && knownCount(graph.graph_stats?.document_count) > 0;

/** Rights of the documentary memory. Selecting another graph never replaces them. */
export const documentaryActions = snapshot => documentaryGraph(snapshot)?.portal_actions ?? null;

/**
 * What the documentary status says about LONG itself, so a Memory Vault that does not
 * exist yet is told apart from a LONG that is not bound at all.
 * 'bound' | 'unbound' (embedded runtime, first ingestion binds it) | 'unconfigured' | 'unknown'
 */
export function longBinding(snapshot) {
  const graph = documentaryGraph(snapshot);
  if (!graph) return 'unknown';
  if (graph.bound === false) return 'unbound';
  if (graph.connected === false) return 'unconfigured';
  return graph.connected === true ? 'bound' : 'unknown';
}
