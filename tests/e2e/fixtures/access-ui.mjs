// #1201: Access presents DS dialogs, a DS row menu and DS toasts on the React
// entry, and the single #adminModal, native disclosures and the toast stack
// on the legacy entry. Access journeys address both through these locators;
// the behaviour each journey asserts is the same on both entries.
import { expect } from '@playwright/test';
import { REACT_ENTRY } from './portal-entry.mjs';

export const ACCESS_DIALOG = REACT_ENTRY ? '[data-slot="dialog-popup"], [data-slot="alert-dialog-popup"]' : '#adminModal';
export const accessDialog = page => page.locator(ACCESS_DIALOG);
// The box whose horizontal overflow the dialog layout must avoid.
export const dialogCard = page => page.locator(REACT_ENTRY ? ACCESS_DIALOG : '.modal-card');
export const dialogFooter = page => page.locator(REACT_ENTRY
    ? '[data-slot="dialog-footer"], [data-slot="alert-dialog-footer"]' : '#adminModal .modal-footer');
export const dialogCloseButton = page => page.locator(REACT_ENTRY ? '[data-slot="dialog-header"] button' : '#adminModal .modal-close');
export const toastRegion = page => page.locator(REACT_ENTRY ? '[data-slot="toast-viewport"]' : '#toastStack');
// Dismiss the newest notification. The DS toast exposes its close control to
// assistive technology once the toast is focused or hovered; a pointer reaches it.
export async function dismissToast(page) {
    if (REACT_ENTRY) await page.locator('[data-slot="toast-close"]').first().click();
    else await page.locator('#toastStack').getByRole('button', { name: 'Dismiss', exact: true }).click();
}
export const grantBox = (page, sid) => (REACT_ENTRY
    ? page.locator('#aoSpaces').getByRole('checkbox', { name: sid, exact: true })
    : page.locator(`.ao-space[value="${sid}"]`));
export const grantBoxes = page => (REACT_ENTRY ? page.locator('#aoSpaces').getByRole('checkbox') : page.locator('.ao-space'));
export const accessRefresh = page => (REACT_ENTRY
    ? page.locator('#accessPageView').getByRole('button', { name: 'Refresh', exact: true })
    : page.locator('[data-action="access-refresh"]'));
export const configError = page => (REACT_ENTRY
    ? accessDialog(page).getByText(/absolute HTTP\(S\) MCP URL/) : page.locator('#aoConfigError'));
// The configuration text itself (the React entry draws it in a DS CodeBlock).
export const snippetText = page => page.locator(REACT_ENTRY ? '#aoSnippet [data-slot="code-block-pre"]' : '#aoSnippet');
// The permission profile selected in the create form.
export async function expectPermissionProfile(page, value) {
    if (REACT_ENTRY) await expect(accessDialog(page).getByRole('combobox', { name: 'Permissions' })).toContainText(value);
    else await expect(page.locator('#ctPerms')).toHaveValue(value);
}
// One action of a token row's menu, opened from its trigger.
export async function rowAction(page, row, name, label) {
    await row.getByLabel(`Actions for token ${name}`).click();
    const item = REACT_ENTRY ? page.getByRole('menuitem', { name: label })
        : page.locator('.row-action-menu[open] .row-action-menu-panel').getByRole('button', { name: label });
    await item.click();
}
