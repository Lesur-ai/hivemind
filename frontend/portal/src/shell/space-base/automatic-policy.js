import { canManagePolicy } from './settings-data.js';

export function expectedAutomaticPolicy(policy) {
  const expected = { source: policy.source, threshold: policy.threshold, space_created_at: policy.space_created_at };
  if (Object.hasOwn(policy, 'authorization_id')) expected.authorization_id = policy.authorization_id;
  return expected;
}

export function automaticPolicyInput(inherit, draft) {
  if (inherit) return 'default';
  return /^\d+$/.test(draft) && Number.isSafeInteger(Number(draft)) ? Number(draft) : null;
}

export function automaticPolicyActions(session) {
  return { settingsSaveAutomaticPolicy: {
    allowed: () => canManagePolicy(session()),
    run: async (ctx, { threshold, expected }) => {
      if (!canManagePolicy(session()) || !ctx.isCurrent()) return { status: 'unauthorized' };
      if (threshold !== 'default' && (!Number.isSafeInteger(threshold) || threshold < 0)) return { status: 'invalid' };
      const result = await ctx.call('space_auto_consolidation', { threshold, expected });
      if (!ctx.isCurrent()) return { status: 'stale' };
      return result;
    },
  } };
}
