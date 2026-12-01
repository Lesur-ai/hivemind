import { expect, test } from '@playwright/test';

// #1600: a confirmed product defect is asserted in place, around the one
// defective assertion only; the test is never marked expected-to-fail, so every
// other assertion stays strict. `check` must still fail on an expect assertion
// (not on a test bug or an action timeout). Once the defect is fixed this guard
// fails until it is removed together with the ticket.
export async function expectKnownDefect(ticket, reason, check) {
    if (!/^#[1-9][0-9]*$/.test(ticket) || !reason) throw new Error(`a known defect needs '#<ticket>' and a reason, got ${ticket}`);
    let failure = null;
    try {
        await check();
    } catch (error) {
        if (error?.matcherResult === undefined) throw error;
        failure = error;
    }
    test.info().annotations.push({ type: 'known-defect', description: `${ticket} ${reason}` });
    expect(failure, `${ticket} ${reason}: the defect no longer reproduces; remove this guard`).not.toBeNull();
}
