/** Production MID bank readers/actions for the dormant Space composition. */
export function midBankComposition() {
  return Object.freeze({
    readers: Object.freeze({
      bank: Object.freeze({
        tab: 'memory',
        when: route => route.tier === 'mid',
        read: context => context.call('bank_list'),
      }),
      settingsBank: Object.freeze({
        tab: 'settings',
        read: context => context.call('bank_list'),
      }),
    }),
    actions: Object.freeze({
      readBankFile: Object.freeze({
        run: (context, filename) => context.call('bank_read', { filename }),
      }),
    }),
  });
}
