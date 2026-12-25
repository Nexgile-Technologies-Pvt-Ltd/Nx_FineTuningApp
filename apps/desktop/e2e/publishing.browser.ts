import { expect, type Page, test } from '@playwright/test';
import { checkScreen } from './wcag';

/**
 * The screens that hand a version to a team server, against what a program can check of WCAG 2.2 level A
 * and AA (NFR-15). There is no server here, so the answers of the engine are played. Two real engines are
 * tested in `server/tests/test_publishing.py`.
 */

const id = (last: string) => `01900000-0000-7000-8017-0000000000${last}`;
const VERSION = id('01');
const ADDRESS = `/#/publishing/versions/${VERSION}`;
const when = '2026-12-01T09:00:00Z';

const sending = {
  id: id('d1'),
  version_id: VERSION,
  server_id: id('a1'),
  server_name: 'Sample server',
  project_there: id('b1'),
  project_name_there: 'Claims',
  line_there: null,
  version_there: null,
  with_rows: true,
  state: 'sending',
  size_bytes: '2500000000',
  received_bytes: '1000000000',
  job_id: id('e1'),
  problem: null,
  next_step: null,
  created_at: when,
  changed_at: when,
};

const ANSWERS: Record<string, unknown> = {
  [`registry/versions/${VERSION}`]: { id: VERSION, name: 'v3', line_name: 'Sample line' },
  'publishing/sendings': [
    sending,
    {
      ...sending,
      id: id('d2'),
      state: 'stopped',
      problem: 'The team server “Sample server” does not answer.',
      next_step: 'Check your connection, then let it go on.',
    },
    { ...sending, id: id('d3'), state: 'arrived', with_rows: false },
    { ...sending, id: id('d4'), state: 'given_up' },
  ],
  [`core/jobs/${id('e1')}`]: { id: id('e1'), note: 'Sending', stopping: null },
  'desktop/team-servers': {
    items: [
      { id: id('a1'), name: 'Sample server', is_signed_in: true },
      { id: id('a2'), name: 'Another sample server', is_signed_in: false },
    ],
  },
  [`publishing/servers/${id('a1')}/places`]: [
    { id: id('b1'), name: 'Claims', business_unit: 'Insurance' },
  ],
  'publishing/plans': {
    export_id: id('c1'),
    version_id: VERSION,
    line_name: 'Sample line',
    number: 3,
    with_rows: true,
    parts: [
      { kind: 'adapter', name: '', files: 2, size_bytes: '1900000000' },
      { kind: 'dataset', name: 'Sample claims, version 2', files: 1, size_bytes: '599000000' },
      { kind: 'tests', name: 'Sample tests, version 1', files: 1, size_bytes: '900000' },
      { kind: 'evaluation', name: '', files: 2, size_bytes: '60000' },
      { kind: 'settings', name: '', files: 1, size_bytes: '10000' },
      { kind: 'guide', name: '', files: 3, size_bytes: '30000' },
    ],
    left_out: [
      { what: 'The base model, Sample student', reason: 'The server gets it from its own source.' },
    ],
    decisions: 2,
    size_bytes: '2500000000',
  },
  [`publishing/origins/${VERSION}`]: {
    origin: {
      version_id: VERSION,
      line_id: id('b2'),
      line_name_there: 'Sample line',
      number_there: 3,
      published_by: 'Dana Sample',
      published_at: when,
      computer: 'sample-laptop',
      has_rows: false,
      notes: ['The rows of “Sample claims, version 2” are not in the export.'],
      scores: [
        {
          run_id: 'r1',
          test_set_name: 'Sample tests',
          test_set_version: 1,
          cases: 80,
          passed: 60,
          critical_failures: 1,
          has_blind_cases: false,
          finished_at: when,
          slices: [
            { name: 'Water', cases: 40, passed: 28 },
            { name: 'Fire', cases: 40, passed: 32 },
          ],
        },
      ],
      decisions: [
        {
          what: 'Release Sample line, v3',
          is_approved: true,
          reason: 'Good enough for my team.',
          decided_by: 'Dana Sample',
          decided_at: when,
        },
      ],
    },
  },
};

/** Everything else, such as the menu, comes from the real engine. */
async function play(page: Page): Promise<void> {
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname.replace('/api/v1/', '');
    if (path in ANSWERS) await route.fulfill({ json: ANSWERS[path] });
    else await route.fallback();
  });
}

test('the uploads of a version, and what may leave the computer', async ({ page }) => {
  await play(page);
  expect(await checkScreen(page, ADDRESS)).toEqual([]);
  await expect(page.getByRole('heading', { name: 'Publish Sample line, v3' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Let it go on' })).toBeVisible();
});

test('the list of what would be sent, with the keyboard alone', async ({ page }) => {
  await play(page);
  await page.goto(ADDRESS);
  await page.getByRole('button', { name: 'List what would be sent' }).press('Enter');
  await expect(page.getByRole('heading', { name: 'What would be sent: 2.5 GB' })).toBeVisible();
  await page.getByLabel('Project on the server').selectOption('Claims (Insurance)');
  await expect(page.getByRole('button', { name: 'Send 2.5 GB to Sample server' })).toBeEnabled();
});

test('where a version on a server came from', async ({ page }) => {
  await play(page);
  await page.addInitScript((current) => {
    const state = { current, servers: [], signIn: null, copyOf: null };
    Object.assign(window, {
      nx: {
        request: async (one: { method?: string; path: string; body?: string | null }) => {
          const answer = await fetch(one.path, {
            method: one.method ?? 'GET',
            body: one.body ?? null,
            headers: { 'Content-Type': 'application/json' },
          });
          const contentType = answer.headers.get('Content-Type') ?? '';
          return { status: answer.status, contentType, body: await answer.text() };
        },
        servers: { state: async () => state, onState: () => () => {} },
      },
    });
  }, id('a1'));
  expect(await checkScreen(page, ADDRESS)).toEqual([]);
  await expect(page.getByRole('heading', { name: /^Where Sample line, v3/ })).toBeVisible();
});
