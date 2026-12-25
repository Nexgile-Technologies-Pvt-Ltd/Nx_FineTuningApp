import AxeBuilder from '@axe-core/playwright';
import { expect, type Page } from '@playwright/test';

/** What a program can check of WCAG 2.2 level A and AA on the screen that is open (NFR-15). */

const RULES = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];
/** So many stops of the Tab key are followed on each screen. */
const STOPS = 150;

/** Opens an address, and says what does not meet the standard, in the light and the dark theme. */
export async function checkScreen(page: Page, address: string): Promise<string[]> {
  const found: string[] = [];
  // From an empty page, because the old screen would otherwise stand there for a moment.
  await page.goto('about:blank');
  await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
  await page.goto(address);
  for (const colorScheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme });
    await settle(page);
    found.push(...(await automaticRules(page)).map((it) => `${colorScheme}: ${it}`));
  }
  found.push(...(await keyboard(page)), ...(await narrow(page)));
  return found;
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
  let wide = 0;
  // A chart draws itself again a moment after the window has changed.
  for (let look = 0; look < 10; look += 1) {
    wide = await page.evaluate(() => document.documentElement.scrollWidth);
    if (wide <= 321) break;
    await page.waitForTimeout(100);
  }
  await page.setViewportSize(before);
  return wide > 321 ? [`The page is ${wide} pixels wide in a window of 320`] : [];
}
