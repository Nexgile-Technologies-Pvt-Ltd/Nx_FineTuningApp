import AxeBuilder from '@axe-core/playwright';
import { expect, type Page } from '@playwright/test';

/** Every rule for WCAG 2.0, 2.1 and 2.2, levels A and AA. */
const RULES = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];

export async function expectAccessible(page: Page): Promise<void> {
  // Something that still fades in has too little contrast for a moment.
  await page.evaluate(() =>
    Promise.all(
      document
        .getAnimations()
        .filter((it) => it.effect?.getComputedTiming().iterations !== Number.POSITIVE_INFINITY)
        .map((it) => it.finished),
    ).then(() => undefined),
  );
  const { violations } = await new AxeBuilder({ page }).withTags(RULES).analyze();
  const found = violations.map(
    (v) => `${v.id}: ${v.help}\n  ${v.nodes.map((n) => n.target.join(' ')).join('\n  ')}`,
  );
  expect(found).toEqual([]);
}

/** Nothing is wider than the window, and no button cuts its own words off. */
export async function expectNothingCutOff(page: Page): Promise<void> {
  const problems = await page.evaluate(() => {
    const found: string[] = [];
    const root = document.documentElement;
    if (root.scrollWidth > root.clientWidth + 1) {
      found.push(`the page is ${root.scrollWidth} wide in a window of ${root.clientWidth}`);
    }
    const inScroller = (element: Element) =>
      element.closest('.nx-table-scroll, .nx-code-scroll') !== null;
    for (const element of document.querySelectorAll<HTMLElement>(
      'button, label, legend, h1, h2, h3, p, dt, dd, .nx-status, .nx-hint, a',
    )) {
      if (inScroller(element) || element.closest('.nx-sr, [hidden]')) continue;
      const box = element.getBoundingClientRect();
      if (box.width === 0) continue;
      if (box.right > root.clientWidth + 1 || box.left < -1) {
        found.push(`outside the window: ${element.textContent?.slice(0, 60)}`);
      }
      if (element.scrollWidth > element.clientWidth + 1 && element.clientWidth > 0) {
        found.push(`cut off: ${element.textContent?.slice(0, 60)}`);
      }
    }
    return found;
  });
  expect(problems).toEqual([]);
}

export interface Focused {
  name: string;
  outline: boolean;
}

/** What has the focus now, and whether a sighted user can see it. */
export async function focused(page: Page): Promise<Focused | null> {
  return page.evaluate(() => {
    const element = document.activeElement;
    if (!(element instanceof HTMLElement) || element === document.body) return null;
    const style = getComputedStyle(element);
    return {
      name: `${element.tagName.toLowerCase()} ${
        element.getAttribute('aria-label') ?? element.textContent?.trim().slice(0, 40) ?? ''
      } ${element.getAttribute('type') ?? ''} in ${element.closest('section')?.id ?? ''}`,
      outline: style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) >= 2,
    };
  });
}
