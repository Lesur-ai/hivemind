// #2228: a user is managed in a drawer opened from its row of the Users table (the row menu is gone). The drawer is
// a modal dialog named by the user's email; the confirmations and edit forms open over it as further dialogs.
import { expect } from '@playwright/test';

export const usersTable = page => page.getByRole('table', { name: 'Users', exact: true });
export const userRow = (page, email) => usersTable(page).getByRole('row', { name: `${email}, open user`, exact: true });
export const userDrawer = (page, email) => page.getByRole('dialog', { name: email, exact: true });

// Open the drawer the way a person does: activate the row. Returns the drawer, once visible.
export async function openUser(page, email) {
  await userRow(page, email).getByRole('cell').first().click();
  const drawer = userDrawer(page, email);
  await expect(drawer).toBeVisible();
  return drawer;
}

// The action buttons of a drawer, in document order, without its two ways to close and the ID copy button.
// The wait on "Close" makes an absence asserted on this list non-vacuous (the drawer is fully drawn).
export async function drawerActions(drawer) {
  await expect(drawer.getByRole('button', { name: 'Close', exact: true })).toBeVisible();
  const names = await drawer.getByRole('button').evaluateAll(buttons => buttons
    .map(button => (button.getAttribute('aria-label') || button.textContent || '').trim()));
  return names.filter(name => !/^Close( user drawer)?$/.test(name) && name !== 'Copy user ID');
}

export async function closeUser(page, drawer) {
  await drawer.getByRole('button', { name: 'Close', exact: true }).click();
  await expect(drawer).toHaveCount(0);
}

// The geometry and look of what a user drawer shows, in document order, so the candidate's drawer can be set against the
// validated mock's (same DS Drawer, same Portal stylesheets) element by element: where it is (relative to the popup and
// to the scrolled content of its panel), how big, and its type, colour, background and radius.
export function drawerFingerprint(drawer) {
  return drawer.evaluate(popup => {
    const panel = popup.querySelector('[data-slot="drawer-panel"]');
    const origin = popup.getBoundingClientRect(), content = panel.getBoundingClientRect();
    const keys = ['fontSize', 'fontWeight', 'lineHeight', 'color', 'backgroundColor', 'borderRadius', 'paddingTop', 'paddingLeft', 'columnGap', 'rowGap'];
    const selector = 'h2, h3, button, [data-slot="lozenge"], [data-slot="badge"], code, th, td, section, p, strong, .hm-identity-muted';
    const inPanel = el => panel.contains(el);
    return [...popup.querySelectorAll(selector)].filter(el => el.getClientRects().length).map(el => {
      const rect = el.getBoundingClientRect(), style = getComputedStyle(el);
      const fixed = !inPanel(el);
      return { tag: el.tagName.toLowerCase() + (el.dataset.slot ? `[${el.dataset.slot}]` : ''), where: fixed ? 'frame' : 'panel',
        region: el.closest('section[aria-label]')?.getAttribute('aria-label') ?? '', inTable: !!el.closest('table'),
        text: (el.getAttribute('aria-label') && !el.textContent.trim() ? el.getAttribute('aria-label') : el.textContent).replace(/\s+/g, ' ').trim().slice(0, 48),
        x: Math.round((rect.left - origin.left) * 10) / 10, y: Math.round((fixed ? rect.top - origin.top : rect.top - content.top + panel.scrollTop) * 10) / 10,
        width: Math.round(rect.width * 10) / 10, height: Math.round(rect.height * 10) / 10,
        ...Object.fromEntries(keys.map(key => [key, style[key]])) };
    });
  });
}

// Frame-by-frame look at an overlay opening or closing, the same function for the candidate and for the design system's Storybook
// (`components-drawer--controlled`, `components-dialog--controlled`), so the two are compared like for like (Dashboard reference gate 3.1).
// A sampler runs on every animation frame of the page from before the trigger until `milliseconds` after it: whether the popup is in the
// document, its bounding box, opacity and transform, whether it still renders its content, and the design system's starting and ending
// style attributes. Returns the frames and the time at which the trigger (`action`, a click or a key) had been performed.
export async function sampleMotion(page, selector, action, milliseconds = 700) {
  await page.evaluate(css => {
    const frames = [], start = performance.now();
    window.__overlayFrames = frames; window.__overlayStop = false; window.__overlayStart = start;
    const round = value => Math.round(value * 10) / 10;
    const tick = () => {
      const element = document.querySelector(css), style = element && getComputedStyle(element), box = element?.getBoundingClientRect();
      frames.push({ t: Math.round(performance.now() - start), present: !!element?.isConnected, opacity: style?.opacity ?? null, transform: style?.transform ?? null,
        box: box ? [round(box.left), round(box.top), round(box.width), round(box.height)] : null, content: !!element && element.textContent.trim().length > 0,
        starting: !!element?.hasAttribute('data-starting-style'), ending: !!element?.hasAttribute('data-ending-style') });
      if (!window.__overlayStop) requestAnimationFrame(tick);
    };
    tick();
  }, selector);
  await page.waitForTimeout(60);
  await action();
  const triggered = await page.evaluate(() => Math.round(performance.now() - window.__overlayStart));
  await page.waitForTimeout(milliseconds);
  const frames = await page.evaluate(() => { window.__overlayStop = true; return window.__overlayFrames; });
  return { frames, triggered };
}

const key = frame => `${frame.opacity}|${frame.transform}|${(frame.box ?? []).join(',')}`;
const resting = frame => frame.present && !frame.starting && !frame.ending && frame.opacity === '1' && (frame.transform === 'none' || /^matrix\(1, 0, 0, 1, 0, 0\)$/.test(frame.transform));
// What an opening did: when the popup appeared, whether it carried the starting style, how long until it rested, and how many different
// (opacity, transform, box) states the frames went through. Animated (gate 3.1): at least three distinct states, the first unlike the last.
export function summarizeOpen({ frames }) {
  const first = frames.findIndex(frame => frame.present);
  if (first < 0) return { appeared: false, animated: false };
  const settledAt = frames.findIndex((frame, index) => index >= first && resting(frame));
  const run = frames.slice(first, settledAt < 0 ? undefined : settledAt + 1);
  const states = new Set(run.map(key)).size;
  return { appeared: true, startedWithStartingStyle: frames[first].starting, millisecondsToRest: settledAt < 0 ? null : frames[settledAt].t - frames[first].t,
    states, animated: states >= 3 && key(run[0]) !== key(run[run.length - 1]) };
}
// What a closing did: how long the popup stayed in the document, with its content still rendered, under the ending style; how many
// different states it went through meanwhile; whether it was removed. Animated (gate 3.1): in the document with its content through at
// least three distinct states before it is removed.
export function summarizeClose({ frames }) {
  const begin = frames.findIndex(frame => frame.present && frame.ending);
  const gone = frames.findIndex((frame, index) => index > Math.max(begin, 0) && !frame.present && frames.slice(0, index).some(earlier => earlier.present));
  if (begin < 0) return { endingStyleSeen: false, removed: gone >= 0, millisecondsInDocument: 0, states: 0, contentRendered: false, animated: false };
  const during = frames.slice(begin, gone < 0 ? undefined : gone);
  const states = new Set(during.map(key)).size;
  const contentRendered = during.every(frame => frame.content);
  return { endingStyleSeen: true, removed: gone >= 0, millisecondsInDocument: gone < 0 ? null : frames[gone].t - frames[begin].t, states, contentRendered,
    animated: gone >= 0 && contentRendered && states >= 3 };
}
