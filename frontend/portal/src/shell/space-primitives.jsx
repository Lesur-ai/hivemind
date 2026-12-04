import React from 'react';
import { Avatar, Badge, Banner, Lozenge, Spinner } from '@lesur-ai/hivemind-ui';

// #1621: stylesheet-free helpers shared by the Spaces screens and the Space
// partition. Importing SpacesView.jsx from space-base moves space.css into the
// shell-space chunk, whose CSS the bundle emits before shell.css; the equal-
// specificity refinements of space.css then lose to the shell base.
export const text = value => value == null ? '' : String(value);

// #3313: the one marker for the option a wizard step recommends (the Ontology cards and the
// instance default of the Consolidation and Compaction steps), so every step paints it the same way.
export const RecommendedBadge = () => <Badge>Recommended</Badge>;

export function Loading({ children }) {
  return <div className="hm-space-loading" role="status"><Spinner label="Loading" />{children}</div>;
}

// A failed server-side rights projection can report an empty action list.
export function spaceAccessLevel(actions) {
  if (!Array.isArray(actions)) return null;
  if (actions.includes('manage')) return 'manage';
  if (actions.includes('write')) return 'write';
  return actions.length === 1 && actions[0] === 'read' ? 'read' : null;
}

// Beside the space title, only what explains a missing action (#2178): "Read only". A session that can write or manage
// needs no badge, and rights that are not known (yet) show nothing, so the title never flashes "Access unknown" (#2240).
export function SpaceAccess({ actions }) {
  return spaceAccessLevel(actions) === 'read' ? <Lozenge status="neutral">Read only</Lozenge> : null;
}

// A person or an agent as the Portal shows one (DS Avatar and name). Shared by Spaces, Users & Groups and Space › Access.
export function SpacePerson({ name }) {
  return <span className="hm-spaces-owner"><Avatar name={name} size="sm" decorative />{name}</span>;
}

// #2810: who created a common space, with its provenance. `value` is the server's
// `created_by`: a recorded account or agent (current name), the historical free
// label, an archive restoration, or a default attribution. Display only.
export function normalizeCreatedBy(value) {
  if (!value || typeof value !== 'object' || !['recorded', 'legacy_owner', 'restored', 'default'].includes(value.source)) return null;
  const name = typeof value.name === 'string' ? value.name.trim() : '';
  return { source: value.source, kind: typeof value.kind === 'string' ? value.kind : '', name };
}

export function CreatedBy({ value, clip = text => text }) {
  const creator = normalizeCreatedBy(value);
  if (!creator) return null;
  const name = clip(creator.name || 'Unnamed account');
  // The name is bounded (full text in its title) so a long free label never widens the list.
  const person = creator.source === 'legacy_owner' || creator.kind
    ? <span className="hm-spaces-owner"><Avatar name={name} size="sm" decorative />
      <span className="hm-created-by-name" title={name}>{name}</span></span> : null;
  const note = { legacy_owner: 'From legacy Owner field', restored: 'Restored from an archive',
    default: 'Default attribution' }[creator.source];
  return <span className="hm-created-by" data-created-by={creator.source}>
    {person}{note ? <span className="hm-space-muted hm-created-by-note">{note}</span> : null}
  </span>;
}

// What Manage gives an agent, wherever one can be granted Manage (space setup, Space › Access).
export function ManageAccessNotice() {
  return <Banner status="warning" title="Manage lets an agent administer a space" announce>
    <p>It can replace the space rules and consolidate every agent’s notes; most agents need only Read + write.</p>
  </Banner>;
}
