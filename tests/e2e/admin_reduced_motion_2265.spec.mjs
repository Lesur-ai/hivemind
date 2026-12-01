// #2265: with prefers-reduced-motion the design system keeps its own fade (Drawer: 300 ms opacity), and the legacy
// surfaces served by the same entry still get no transition and no animation. The legacy rule is
// src/live_mem/static/css/admin.css; the design-system reference is the Storybook Drawer under reduced motion
// (opacity, 0.3 s, 15 distinct frames on open, mounted about 290 ms on close).
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT, routePortal } from './fixtures/portal-634.mjs';

const ENTRY = fs.readFileSync(path.join(ROOT, 'src/live_mem/static/admin-react.html'), 'utf8');
const POPUP = '[data-slot="drawer-popup"]';

async function portal(page, reducedMotion) {
    await page.emulateMedia({ reducedMotion });
    await routePortal(page);
    await page.route(`${ORIGIN}/`, route => route.fulfill({ status: 200, contentType: 'text/html', body: ENTRY }));
}

async function sampleTransition(page, action, { property, closing = false, trackPosition = false, fractions }) {
    // Observe the real transition before the action and seek on its timeline.
    // Frame drops on busy runners cannot erase intermediate values this way.
    await page.evaluate(({ selector, property, closing, trackPosition, fractions }) => {
        window.__drawerTransition = new Promise(resolve => {
            let samples;
            let closingStartedAt;
            const finish = (mountedMs = 0) => {
                observer.disconnect();
                resolve({ samples: samples ?? [], mountedMs });
            };
            const observer = new MutationObserver(() => {
                const popup = document.querySelector(selector);
                if (!popup) {
                    if (closing) finish(closingStartedAt === undefined ? 0 : performance.now() - closingStartedAt);
                    return;
                }
                if (samples || popup.hasAttribute('data-starting-style')
                    || popup.hasAttribute('data-ending-style') !== closing) return;
                const transition = popup.getAnimations().find(animation =>
                    animation instanceof CSSTransition && animation.transitionProperty === property);
                if (!transition) { finish(); return; }
                if (closing) closingStartedAt = performance.now();

                // An animation on the popup or a parent can move the drawer
                // while opacity is changing. Seek those timelines as well.
                const animations = [transition];
                if (trackPosition) {
                    for (let node = popup; node; node = node.parentElement) {
                        animations.push(...node.getAnimations().filter(animation =>
                            animation !== transition && animation.playState === 'running'
                            && Number.isFinite(animation.effect.getComputedTiming().activeDuration)));
                    }
                }
                const clocks = animations.map(animation => ({
                    animation,
                    time: animation.currentTime ?? 0,
                    duration: animation.effect.getComputedTiming().activeDuration,
                }));
                for (const { animation } of clocks) animation.pause();
                samples = fractions.map(fraction => {
                    for (const { animation, duration } of clocks) animation.currentTime = duration * fraction;
                    return {
                        x: Math.round(popup.getBoundingClientRect().x),
                        opacity: Number(getComputedStyle(popup).opacity).toFixed(2),
                    };
                });
                for (const { animation, time } of clocks) {
                    if (animation === transition && !closing) animation.finish();
                    else {
                        animation.currentTime = time;
                        animation.play();
                    }
                }
                // Let Base UI finish the closing transition and remove the
                // popup on its own so the mounting time is measured live.
                if (!closing) finish();
            });
            observer.observe(document.body, {
                childList: true, subtree: true, attributes: true,
                attributeFilter: ['data-starting-style', 'data-ending-style'],
            });
        });
    }, { selector: POPUP, property, closing, trackPosition, fractions });
    await action();
    return page.evaluate(() => window.__drawerTransition);
}

test('reduced motion: the shell drawer keeps the design-system opacity fade on open and on close', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await portal(page, 'reduce');
    await page.goto(`${ORIGIN}/#/dashboard`);
    const trigger = page.getByRole('button', { name: 'Menu', exact: true });
    await expect(trigger).toBeVisible();

    const fade = { property: 'opacity', fractions: Array.from({ length: 13 }, (_, index) => index / 12) };
    const { samples: open } = await sampleTransition(page, () => trigger.click(), { ...fade, trackPosition: true });
    const popup = page.locator(POPUP);
    await expect(popup).toBeVisible();
    // Computed style: the design system's reduced-motion declaration reaches the element.
    const style = await popup.evaluate(node => { const cs = getComputedStyle(node); return { property: cs.transitionProperty, duration: cs.transitionDuration }; });
    expect(style).toEqual({ property: 'opacity', duration: '0.3s' });
    expect(new Set(open.map(sample => sample.opacity)).size).toBeGreaterThanOrEqual(8);
    expect(new Set(open.map(sample => sample.x)).size).toBeLessThanOrEqual(2);

    const { samples: close, mountedMs } = await sampleTransition(page, () => page.keyboard.press('Escape'), { ...fade, closing: true });
    expect(new Set(close.map(sample => sample.opacity)).size).toBeGreaterThanOrEqual(8);
    expect(mountedMs).toBeGreaterThanOrEqual(200);
    await expect(popup).toHaveCount(0);
});

test('reduced motion off: the drawer still slides (unchanged by the legacy rule)', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await portal(page, 'no-preference');
    await page.goto(`${ORIGIN}/#/dashboard`);
    const trigger = page.getByRole('button', { name: 'Menu', exact: true });
    const { samples: slide } = await sampleTransition(page, () => trigger.click(), {
        property: 'transform', fractions: [0, 0.15, 0.3, 0.5, 1],
    });
    expect(new Set(slide.map(sample => sample.x)).size).toBeGreaterThan(3);
    await expect(page.locator(POPUP)).toBeVisible();
});

test('reduced motion: legacy elements served by the same entry get no transition and no animation', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await portal(page, 'reduce');
    await page.goto(`${ORIGIN}/#/dashboard`);
    await page.waitForSelector('.hm-legacy-island #content');
    const probes = await page.evaluate(() => {
        const host = document.querySelector('.hm-legacy-island #content');
        // The legacy classes that animate in admin.css, and plain elements asking for a transition and an animation.
        const make = (className, style = '') => { const el = document.createElement('div'); el.className = className; el.style.cssText = style; host.append(el); return el; };
        const read = (el, pseudo) => { const cs = getComputedStyle(el, pseudo); return { transition: `${cs.transitionProperty} ${cs.transitionDuration}`, animation: `${cs.animationName} ${cs.animationDuration}` }; };
        const result = {};
        for (const name of ['spinner', 'skeleton-row', 'dot-running', 'dash-pulse', 'consol-bar-indeterminate', 'consol-tile-active', 'toast', 'btn']) result[name] = read(make(name));
        const inline = make('legacy-probe', 'transition: all 1s; animation: spin 1s linear infinite');
        result.inline = read(inline); result.inlineBefore = read(inline, '::before'); result.inlineAfter = read(inline, '::after');
        return result;
    });
    for (const [name, value] of Object.entries(probes)) {
        expect(value.transition, `${name} transition`).toBe('none 0s');
        expect(value.animation, `${name} animation`).toBe('none 0s');
    }
});
