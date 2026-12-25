import { readdirSync } from 'node:fs';
import { expect, type Page, test } from '@playwright/test';
import { fillWorkspace } from './sample-workspace';
import { checkScreen } from './wcag';

/**
 * Every screen of every module that is switched on, against what a program can check of WCAG 2.2
 * level A and AA (NFR-15). There is no list of screens to keep up to date: the routes come from
 * the `feature.tsx` files. A screen of one thing, such as `/datasets/versions/:id`, is opened
 * through a link that another screen has. When there is no such link, because the test workspace is
 * empty, only its message "not found" is checked, and the test says so.
 *
 * To check the modules that are switched off by default too:
 *
 *   uv run nx e2e --enable datasets --enable training … -- accessibility.browser
 *
 * What a program cannot check is in docs/accessibility.md.
 */

test.describe.configure({ mode: 'parallel' });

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

const pattern = (route: string) => new RegExp(`^#${route.replace(/:[A-Za-z]+/g, '[^/?]+')}(\\?|$)`);

const links = (page: Page): Promise<string[]> =>
  page
    .locator('a[href^="#/"]')
    .evaluateAll((all) => all.map((link) => link.getAttribute('href') ?? ''));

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
        const found = await checkScreen(page, `/${address}${query}`);
        for (const href of await links(page)) seen.add(href);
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
