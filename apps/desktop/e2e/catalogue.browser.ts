import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';

async function expectAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
}

test('a rule hides a model from the catalogue, with the keyboard only', async ({ page }) => {
  await page.goto('/#/catalogue');
  await expect(page.getByText('Granite 4.2 30B')).toBeVisible();
  await expect(page.getByText('made on')).toBeVisible();
  await page.getByRole('button', { name: 'Rules for models' }).press('Enter');
  await page.getByRole('button', { name: 'Add rule' }).press('Enter');
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('By', { exact: true }).selectOption('publisher');
  await dialog.getByLabel('Publisher').selectOption('IBM');
  await dialog.getByLabel('Reason').fill('Only for this test.');
  await page.keyboard.press('Enter');
  await expect(page.getByText('The rule was changed')).toBeVisible();
  await page.goto('/#/catalogue');
  await expect(page.getByText('Gemma 4 E2B')).toBeVisible();
  await expect(page.getByText('Granite 4.2 30B')).toBeHidden();

  // The other tests share this workspace, so the rule goes again.
  await page.getByRole('button', { name: 'Rules for models' }).press('Enter');
  const rule = page.getByRole('row').filter({ hasText: 'Only for this test.' });
  await rule.getByRole('button', { name: 'Remove rule' }).press('Enter');
  await page.getByRole('alertdialog').getByRole('button', { name: 'Remove rule' }).press('Enter');
  await expect(rule).toHaveCount(0);
});

test('the page of a hosted model names the terms that lock it as a teacher', async ({ page }) => {
  await page.goto('/#/catalogue/models/claude-opus-5-6');
  const teacher = page.getByRole('group', { name: 'Teacher: not allowed' });
  await expect(teacher).toContainText('Section D.4');
  await expect(teacher.getByRole('link')).toHaveAttribute('href', /anthropic\.com/);
  await expect(page.getByText('It is not legal advice')).toBeVisible();
});

test('a connection to a model service stays off until its address is allowed', async ({ page }) => {
  await page.goto('/#/catalogue');
  await page.getByRole('button', { name: 'Connections' }).press('Enter');
  await expect(page.getByText('No connections yet')).toBeVisible();
  await page.getByRole('button', { name: 'Add connection' }).first().press('Enter');
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Name', { exact: true }).fill('Sample connection');
  await dialog.getByLabel('Key', { exact: true }).fill('sample-key-0001');
  await dialog.getByLabel('Keep the key only until the app closes').press('Space');
  await page.keyboard.press('Enter');
  await expect(page.getByText('Address not allowed yet')).toBeVisible();
  await expect(page.getByText('sample-key-0001')).toHaveCount(0);
});

/** A folder with a tiny model. EVERYTHING IN IT IS MADE UP: the weights are zeros. */
async function sampleModel(folder: string): Promise<void> {
  const shape = [64, 8];
  const size = 64 * 8 * 4;
  const header = Buffer.from(
    JSON.stringify({ embed: { dtype: 'F32', shape, data_offsets: [0, size] } }),
  );
  const length = Buffer.alloc(8);
  length.writeBigUInt64LE(BigInt(header.length));
  const config = {
    architectures: ['Qwen3ForCausalLM'],
    model_type: 'qwen3',
    hidden_size: 8,
    max_position_embeddings: 4096,
    num_attention_heads: 2,
    num_hidden_layers: 2,
    vocab_size: 64,
  };
  const tokenizer = { model: { type: 'BPE', vocab: { a: 0 } }, added_tokens: [] };
  const files = {
    'model.safetensors': Buffer.concat([length, header, Buffer.alloc(size)]),
    'config.json': JSON.stringify(config),
    'tokenizer.json': JSON.stringify(tokenizer),
    'tokenizer_config.json': '{}',
    'pytorch_model.bin': 'This stands for a pickle file.',
  };
  for (const [name, content] of Object.entries(files)) await writeFile(join(folder, name), content);
}

test('a model from a folder is looked at, imported by a real job and removed', async ({ page }) => {
  const folder = await mkdtemp(join(tmpdir(), 'nx sample ä '));
  const name = `Sample tiny ${Date.now()}`;
  try {
    await sampleModel(folder);
    await page.goto('/#/catalogue');
    await page.getByRole('button', { name: 'Import a model' }).press('Enter');
    await page
      .getByLabel('Place', { exact: true })
      .selectOption({ label: 'A folder on this computer' });
    await page.getByLabel('Folder', { exact: true }).fill(folder);
    await page.getByLabel('Name of the model').fill(name);
    await page.keyboard.press('Enter');

    await expect(page.getByText('The files name no licence').first()).toBeVisible();
    await expect(page.getByRole('button', { name: 'Import the model' })).toHaveCount(0);
    await page.getByLabel('Licence of the model').fill('Sample contract, made up');
    await page.keyboard.press('Enter');
    await page.getByLabel('Who approved this licence?').fill('Sample Counsel');
    await page.getByText('Files that stay out').click();
    await expect(page.getByText(/pytorch_model\.bin/)).toBeVisible();
    await expectAccessible(page);
    await page.getByRole('button', { name: 'Import the model' }).press('Enter');

    await page.getByRole('link', { name: 'Open the model' }).click({ timeout: 30_000 });
    await expect(page.getByRole('heading', { level: 1, name })).toBeVisible();
    await expect(page.getByText('On this computer').first()).toBeVisible();
    await expect(page.getByText(/because the chat template is missing/)).toBeVisible();
    await expect(page.getByRole('group', { name: 'Teacher: not allowed' })).toBeVisible();
    await expectAccessible(page);
    await page.getByRole('button', { name: 'Remove from the catalogue' }).press('Enter');
    await page.getByRole('button', { name: 'Remove the model' }).press('Enter');
    await expect(page.getByRole('heading', { level: 1, name: 'Model catalogue' })).toBeVisible();
    await expect(page.getByRole('main').getByText('Granite 4.2 30B')).toBeVisible();
    await expect(page.getByRole('main').getByText(name)).toHaveCount(0);
  } finally {
    await rm(folder, { recursive: true, force: true });
  }
});
