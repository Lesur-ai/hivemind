// #1197 recovery: the Spaces list, Space frame, Memory and Active work hooks
// of both entries. The legacy entry keeps its markup classes; the React entry
// draws DS components with data hooks and no legacy class (admin.css would
// otherwise style them). Each selector matches exactly one of the two, so the
// same assertions run unchanged against both entries.
import { expect } from '@playwright/test';
import { REACT_ENTRY } from './portal-entry.mjs';

export const NOTE = ':is(.sd-note, [data-note-id])';
export const NOTE_CONTENT = ':is(.sd-note-content, .hm-note-content)';
export const FACET = ':is(.sd-facet, [data-hm-facet])';
export const MEMORY_BAR = ':is(.sd-memory-bar, .hm-memory-bar)';
export const SPACE_DETAILS = ':is(.sd-frame__details, [data-space-details])';
export const ACTIVITY_STATUS = ':is(.sd-activity-head .status-dot-label, .hm-activity-head [data-slot="lozenge"])';
export const ACTIVITY_JOB = ':is(.sd-activity-job, [data-activity-job])';
// Severity markers: the legacy dot classes, or the React row/job severity hooks.
export const severity = level => `:is(.dot-${level}, [data-severity="${level}"])`;
export const ACTIVITY_HEAD = ':is(.sd-activity-head, .hm-activity-head)';
export const headSeverity = level => `:is(.sd-activity-head .dot-${level}, .hm-activity-head[data-severity="${level}"])`;
export const ACTIVITY_SECTION = ':is(.sd-activity, .hm-activity)';
export const PROGRESS = ':is(progress, [role="progressbar"])';
export const TIMESTAMP = ':is(.mono-data, .hm-space-time)';
export const SPACES_ACTIVITY = ':is(.spaces-activity-link, [data-spaces-activity])';
export const SPACES_STATUS = ':is(.status-dot-label, [data-spaces-activity] [data-slot="lozenge"])';
export const KV = ':is(.sd-kv, [data-space-kv])';
export const META_ROW = ':is(.sd-meta-row, .hm-space-meta)';
export const METRICS = ':is(.sd-metrics, .hm-space-metrics)';
export const METRIC_VALUE = ':is(.sd-metrics .summary-stats__value, .hm-space-metrics .hm-space-figure)';
export const MID_ACTIONS = ':is(.tier-mid .sd-tier-actions, [data-memory-actions="mid"])';
export const MID_TIER_LABEL = ':is(#sdMidPanel .panel-header .micro-label, #sdMidPanel h2 [data-tier-label])';
export const FILTERS_TOGGLE = ':is(.sd-filters-toggle, [data-memory-filters-toggle])';
export const PAGE_TITLE = ':is(.page-header h1, .hm-space-heading h1, .hm-spaces-title h1)';

export const tierToggle = (page, tier) => page.getByRole('button', { name: tier === 'mid' ? 'MID Memory Bank' : 'SHORT Live notes', exact: true });

// The Space details disclosure: a native <details> or the DS Collapsible.
const detailsTrigger = page => REACT_ENTRY
    ? page.locator('[data-space-details]').getByRole('button', { name: 'Space details' })
    : page.locator('.sd-frame__details summary');
export async function expectSpaceDetailsClosed(page) {
    if (REACT_ENTRY) await expect(detailsTrigger(page)).toHaveAttribute('aria-expanded', 'false');
    else await expect(page.locator('.sd-frame__details')).not.toHaveAttribute('open', '');
}
export const toggleSpaceDetails = page => detailsTrigger(page).click();
export async function openSpaceDetails(page) {
    await detailsTrigger(page).click();
    await expect(page.locator('#sdFrameDetails')).toBeVisible();
}

// The SHORT category filter: a native select, or the DS Select (listbox).
export async function selectShortCategory(page, value) {
    if (!REACT_ENTRY) return page.locator('#sdShortCategory').selectOption(value);
    await page.locator('#sdShortFilters').getByRole('combobox', { name: 'Category' }).click();
    await page.getByRole('listbox').getByRole('option', { name: value, exact: true }).click();
}
export const shortCategory = page => REACT_ENTRY
    ? page.locator('#sdShortFilters').getByRole('combobox', { name: 'Category' })
    : page.locator('#sdShortCategory');

export const MARKDOWN = ':is(.markdown-body, .hm-markdown)';

// A text input's 44px pointer region: the input itself, or the transparent
// DS hit region around it, which must hand focus to the input.
export async function inputHitBox(page, input) {
    if (!REACT_ENTRY) return input.boundingBox();
    const region = input.locator('xpath=ancestor::*[@data-hit-region][1]');
    const box = await region.boundingBox();
    await page.mouse.click(box.x + box.width / 2, box.y + 1);
    await expect(input).toBeFocused();
    return box;
}

// The consolidation launcher: the legacy #adminModal, or the DS dialog the
// DS screens share with the Dashboard (#1199, #1197 recovery).
export const launcher = page => REACT_ENTRY ? page.getByRole('dialog') : page.locator('#adminModal');
export const notifications = page => REACT_ENTRY ? page.getByRole('region', { name: 'Notifications' }) : page.locator('#toastStack');
