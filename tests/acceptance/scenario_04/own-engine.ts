/** The engine of scenario 4, and what every test of it does. See `engine.py`. */
import { fileURLToPath } from 'node:url';
import type { EngineClient, Schemas } from '../../../packages/api-client/src/index';
import { approve, type Line, makeLine } from '../scenario_05/own-engine';
import { unwrap } from '../support/app';
import { withEngine } from '../support/own-engine';
import { expect, type Page } from '../support/playwright.mjs';

export { expect, unwrap };

export const ONE = 'Sample Tiny One 1B';
export const TWO = 'Sample Tiny Two 2B';
export const THREE = 'Sample Tiny Three 3B';
export const TOO_LARGE = 'Sample Far Too Large 120B';

export const test = withEngine(new URL('engine.py', import.meta.url), {
  'graphics card': 'no computer that runs these tests has one, so a card with 24 GB is made up',
  models: 'they are made up, and the estimate knows only their size',
  'training program': 'it writes made-up events, in the place of the worker in the add-on pack',
});

/** A model line whose frozen dataset a person has approved for training. */
export async function lineToTrain(engine: EngineClient, name: string): Promise<Line> {
  const line = await makeLine(engine, name);
  // The first look at the options asks for the approval.
  const query = { project_id: line.projectId, line_id: line.id };
  await engine.GET('/api/v1/training/options', { params: { query } });
  const open = { project_id: line.projectId, state: ['open' as const] };
  const gates = await unwrap(engine.GET('/api/v1/registry/gates', { params: { query: open } }));
  for (const gate of gates.items) {
    await approve(engine, gate.id, 'Sample: I have read 20 of the rows');
  }
  return line;
}

/** Opens the launch screen, chooses these models, and looks at the plan. Nothing starts. */
export async function planFor(
  screens: Page,
  goTo: (path: string) => Promise<void>,
  line: Line,
  name: string,
  models: readonly string[],
  epochs?: number,
): Promise<void> {
  await goTo(`/training?project=${line.projectId}&line=${line.id}`);
  await screens.getByRole('button', { name: 'New training' }).first().click();
  const choices = screens.getByRole('group', { name: 'Candidates' });
  await expect(choices.getByRole('checkbox').first()).toBeVisible();
  for (const box of await choices.getByRole('checkbox').all()) await box.uncheck();
  for (const model of models) await choices.getByRole('checkbox', { name: model }).check();
  await expect(screens.getByText(`${models.length} chosen`)).toBeVisible();
  await screens.getByLabel('Name', { exact: true }).fill(name);
  if (epochs !== undefined) {
    await screens.locator('summary', { hasText: 'Settings' }).click();
    await screens.getByLabel('Epochs', { exact: true }).fill(String(epochs));
  }
  // The advice for these models may arrive after the click and change a setting. Then the page asks for a new plan.
  const old = screens.getByText('This plan belongs to your choices from before');
  await expect(async () => {
    await screens.getByRole('button', { name: /^Show the (new )?plan$/ }).click();
    await expect(planOf(screens, models[0] ?? '')).toBeVisible();
    await screens.waitForTimeout(700);
    await expect(old).toBeHidden({ timeout: 100 });
  }).toPass();
}

export const planOf = (screens: Page, model: string) =>
  screens.getByRole('region', { name: model, exact: true });

/** What stands beside a word such as “Memory” in a list of facts. */
export const fact = (place: ReturnType<typeof planOf>, label: string) =>
  place
    .locator('dt', { hasText: new RegExp(`^${label}$`) })
    .locator('xpath=following-sibling::dd[1]');

export const runsOf = (engine: EngineClient, line: Line) =>
  unwrap(engine.GET('/api/v1/training/runs', { params: { query: { line_id: line.id } } }));

export const comparison = (screens: Page) =>
  screens
    .getByRole('grid', { name: 'Candidates' })
    .or(screens.getByRole('table', { name: 'Candidates' }));

export type Run = Schemas['RunView'];
export const HERE = fileURLToPath(new URL('.', import.meta.url));
