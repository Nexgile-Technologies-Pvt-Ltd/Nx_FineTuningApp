import { readdirSync } from 'node:fs';
import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';
import { fillWorkspace } from './sample-workspace';

/**
 * Every screen of every module that is switched on, against what a program can check of WCAG 2.2
 * level A and AA (NFR-15). There is no list of screens to keep up to date: the routes come from
 * the `feature.tsx` files. A screen of one thing, such as `/datasets/versions/:id`, is opened
 * through a link that another screen has. When there is no such link, because the test workspace is
 * empty, only its message "not found" is checked, and the test says so.
 *
 * To check the modules that are switched off by default too:
 *
 *   uv run nx e2e --enable datasets training … -- accessibility.browser
 *
 * What a program cannot check is in docs/assurance/accessibility.md.
 */

test.describe.configure({ mode: 'parallel' });

const RULES = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];
const MODULES = readdirSync(new URL('../src/renderer/features', import.meta.url), {
  withFileTypes: true,
})
  .filter((entry) => entry.isDirectory())
  .map((entry) => entry.name);

/**
 * What does not meet the standard yet, with the issue where its owner knows about it. A finding
 * that is not in this list fails the test. Take a line out when it is repaired.
 */
const KNOWN: ReadonlyArray<{ route: string; finding: RegExp; issue: number }> = [
  { route: '/sources', finding: /label-content-name-mismatch/, issue: 8 },
  { route: '/curation/categories', finding: /pixels wide in a window of 320/, issue: 10 },
  { route: '/curation/privacy/rules', finding: /pixels wide in a window of 320/, issue: 10 },
  { route: '/compute', finding: /label-content-name-mismatch/, issue: 15 },
];

const UNKNOWN = '01900000-0000-7000-8000-00000000dead';
/** So many stops of the Tab key are followed on each screen. */
const STOPS = 150;

interface Feature {
  module: string;
  routes: Array<{ path: string }>;
}

async function readRoutes(page: Page): Promise<string[]> {
  await page.goto('/');
  return page.evaluate(async () => {
    // The development server hands out each source file as a module.
    const path = '/app/features.ts';
    const { allFeatures } = (await import(/* @vite-ignore */ path)) as { allFeatures: Feature[] };
    const status = await (await fetch('/api/v1/core/status')).json();
    const real = new Set<string>(
      status.modules
        .filter((it: { source: string }) => it.source === 'real')
        .map((it: { name: string }) => it.name),
    );
    return allFeatures
      .filter((it) => it.module === 'desktop' || real.has(it.module))
      .flatMap((it) => it.routes.map((route) => `${it.module} ${route.path}`));
  });
}

/** Waits until the screen has its heading, or a message such as "not found", and stands still. */
async function settle(page: Page): Promise<void> {
  const arrived = page.locator('main h1, main .nx-state, main [role="alert"]');
  await expect(arrived.first()).toBeVisible({ timeout: 15_000 });
  await expect(page.locator('main [aria-busy="true"]')).toHaveCount(0, { timeout: 15_000 });
  await page.evaluate(
    () => new Promise((done) => requestAnimationFrame(() => setTimeout(done, 50))),
  );
  await page.evaluate(() =>
    Promise.all(
      document
        .getAnimations()
        .filter((it) => it.effect?.getComputedTiming().iterations !== Number.POSITIVE_INFINITY)
        .map((it) => it.finished.catch(() => undefined)),
    ).then(() => undefined),
  );
}

const pattern = (route: string) => new RegExp(`^#${route.replace(/:[A-Za-z]+/g, '[^/?]+')}(\\?|$)`);

const links = (page: Page): Promise<string[]> =>
  page
    .locator('a[href^="#/"]')
    .evaluateAll((all) => all.map((link) => link.getAttribute('href') ?? ''));

async function automaticRules(page: Page): Promise<string[]> {
  const { violations } = await new AxeBuilder({ page }).withTags(RULES).analyze();
  return violations.map(
    (it) => `${it.id}: ${it.help} (${it.nodes.map((node) => node.target.join(' ')).join(', ')})`,
  );
}

/** Goes through the screen with the Tab key. Each stop must be seen, and must be in view. */
async function keyboard(page: Page): Promise<string[]> {
  const found = new Set<string>();
  // The frame puts the focus on the heading. The walk has to start above it.
  await page.evaluate(() => {
    const start = document.createElement('span');
    start.tabIndex = -1;
    document.body.prepend(start);
    start.focus();
  });
  for (let stop = 0; stop < STOPS; stop += 1) {
    await page.keyboard.press('Tab');
    const problem = await page.evaluate(() => {
      const at = document.activeElement as HTMLElement | null;
      if (!at || at === document.body) return 'end';
      const name = (at.getAttribute('aria-label') ?? at.textContent ?? '').trim().slice(0, 40);
      const which = `<${at.localName}> “${name}”`;
      const box = at.getBoundingClientRect();
      if (box.width === 0 || box.height === 0) return `${which} has the focus and is not visible`;
      // Something around it may draw the ring, such as the row of a table or a label.
      let seen = false;
      for (let it: HTMLElement | null = at, up = 0; it && up < 4; it = it.parentElement, up += 1) {
        const style = getComputedStyle(it);
        if (style.outlineStyle !== 'none' && Number.parseFloat(style.outlineWidth) >= 1)
          seen = true;
      }
      if (!seen) return `${which} does not show that it has the focus`;
      const x = Math.min(Math.max(box.left + box.width / 2, 0), innerWidth - 1);
      const y = Math.min(Math.max(box.top + Math.min(box.height / 2, 12), 0), innerHeight - 1);
      const top = document.elementFromPoint(x, y);
      if (top && !at.contains(top) && !top.contains(at) && !at.closest('label')?.contains(top)) {
        return `${which} has the focus and lies under something else`;
      }
      return null;
    });
    if (problem === 'end') break;
    if (problem) found.add(problem);
  }
  return [...found];
}

/** 1.4.10: at 320 pixels nobody has to scroll to the side. Tables may scroll inside themselves. */
async function narrow(page: Page): Promise<string[]> {
  const before = page.viewportSize() ?? { width: 1280, height: 720 };
  await page.setViewportSize({ width: 320, height: 640 });
  const wide = await page.evaluate(() => document.documentElement.scrollWidth);
  await page.setViewportSize(before);
  return wide > 321 ? [`The page is ${wide} pixels wide in a window of 320`] : [];
}

let known = new Map<string, string>();

test.beforeAll(async ({ request }) => {
  known = await fillWorkspace(request);
});

for (const module of MODULES) {
  test(`the screens of ${module}`, async ({ page }) => {
    test.setTimeout(180_000);
    const routes = (await readRoutes(page))
      .filter((it) => it.startsWith(`${module} `))
      .map((it) => it.slice(module.length + 1));
    test.skip(routes.length === 0, `The module ${module} is switched off.`);
    const seen = new Set<string>();
    // Screens without a parameter first, because they have the links to the others.
    routes.sort((a, b) => a.split(':').length - b.split(':').length);
    for (const route of routes) {
      await test.step(route, async () => {
        const linked = known.get(route) ?? [...seen].find((href) => pattern(route).test(href));
        const address = linked ?? `#${route.replace(/:[A-Za-z]+/g, UNKNOWN)}`;
        if (!linked && route.includes(':')) {
          test.info().annotations.push({ type: 'only "not found"', description: route });
        }
        const query = address.includes('?') ? '' : `?project=${known.get('project')}`;
        const found: string[] = [];
        // From an empty page, because the old screen would otherwise stand there for a moment.
        await page.goto('about:blank');
        await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
        await page.goto(`/${address}${query}`);
        for (const colorScheme of ['light', 'dark'] as const) {
          await page.emulateMedia({ colorScheme });
          await settle(page);
          found.push(...(await automaticRules(page)).map((it) => `${colorScheme}: ${it}`));
        }
        for (const href of await links(page)) seen.add(href);
        found.push(...(await keyboard(page)), ...(await narrow(page)));
        const open = KNOWN.filter((it) => it.route === route);
        for (const { finding, issue } of open) {
          const there = found.some((it) => finding.test(it));
          const type = there ? 'known' : 'repaired, take it out of KNOWN';
          test.info().annotations.push({ type, description: `${route}: ${finding} (#${issue})` });
        }
        const added = found.filter((it) => !open.some(({ finding }) => finding.test(it)));
        expect.soft(added, `${route} at ${address}`).toEqual([]);
      });
    }
  });
}
