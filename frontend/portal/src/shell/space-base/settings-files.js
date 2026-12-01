import { permitted } from './recovery.js';

// #1612: space description from the shared session. The call is the existing tool;
// the server decides the current per-space right and tickets the effect. The client
// only avoids offering what the session lacks. #2120: the Portal no longer offers
// direct MID file reading-for-edit, saving or deletion; consolidation owns MID content.
export const canEditDescription = identity => permitted(identity, 'write') && identity?.mode !== 'read_only';

export const MAX_DESCRIPTION_CHARS = 500;
export const MAX_DISPLAY_NAME_CHARS = 120;

const UNKNOWN = 'No answer was received. The change may or may not have been applied. Refresh before trying again.';
const text = value => typeof value === 'string' ? value : '';

/** A refusal in the person's words; never asks for a token or another login. */
export function refusalMessage(result) {
  if (!result || result.transport_unconfirmed === true) return UNKNOWN;
  if (result.code === 'auth17_session_unavailable') return 'This change is not available yet with your sign-in.';
  if (result.code === 'access_denied' || /^Access denied to space\b/i.test(text(result.message))) return 'You no longer have the right to change this space. Nothing was changed.';
  if (result.code === 'auth17_commit_unqualified') return 'This deployment cannot commit this change yet. Nothing was changed.';
  return text(result.message) || 'The change was not applied.';
}

const outcome = (result, success) => success.includes(result?.status) ? { status: 'ok' } : { status: 'error', message: refusalMessage(result) };

export function descriptionActions(session) {
  return {
    settingsSaveDisplayName: { allowed: () => canEditDescription(session()), run: async (ctx, { displayName }) => {
      const value = text(displayName).trim();
      if (value.length > MAX_DISPLAY_NAME_CHARS) return { status: 'error', message: `Enter a display name of up to ${MAX_DISPLAY_NAME_CHARS} characters.` };
      return outcome(await ctx.call('space_update', { display_name: value }), ['ok']);
    } },
    settingsSaveDescription: { allowed: () => canEditDescription(session()), run: async (ctx, { description }) => {
      const value = text(description).trim();
      if (!value || value.length > MAX_DESCRIPTION_CHARS) return { status: 'error', message: `Enter a description of up to ${MAX_DESCRIPTION_CHARS} characters.` };
      return outcome(await ctx.call('space_update', { description: value }), ['ok']);
    } },
  };
}
