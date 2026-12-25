import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';

/** The admin console on the real engine: each part, and an action from the click to its log entry. */

async function expectAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
}

test('the console shows each part, and checks the activity log', async ({ page }) => {
  await page.goto('/#/security/console');
  const parts = page.getByRole('grid', { name: 'Parts of the app' });
  const works = parts.getByRole('row', { name: /^Database/ }).getByText('Works');
  await expect(works).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole('tab', { name: 'Sign-in' })).toHaveCount(0);
  await expectAccessible(page);

  await page.getByRole('button', { name: 'Check the whole activity log' }).click();
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Start' }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const done = page.getByRole('grid', { name: 'What admins did here last' });
  await expect(done.getByRole('row', { name: /Check the whole activity log Done/ })).toBeVisible({
    timeout: 30_000,
  });
});

/**
 * The pages for a team server. This engine has no login service, so its answers are played here. All
 * names are made up. What the engine really answers is in `test_custom_roles.py` and `test_scim.py`.
 */
const ANA = '01900000-0000-7000-8000-0000000000b1';
const LOGIN = '01900000-0000-7000-8000-00000000000a';
const ana = {
  id: ANA,
  provider_id: LOGIN,
  name: 'Ana Diaz',
  email: 'ana@example.com',
  signed_in_at: '2026-12-24T09:00:00Z',
  listed_id: ANA,
  waits: false,
};
const PLAYED: Record<string, unknown> = {
  'my-rights': { everywhere: ['look', 'manage'], projects: [], people_sign_in: true },
  people: {
    people: [ana, { ...ana, id: LOGIN, name: 'Ben Osei', email: null, signed_in_at: null }],
    there_are_more: false,
    waiting: [{ ...ana, id: LOGIN, name: 'Ben Osei', waits: true }],
  },
  [`people/${ANA}/access`]: {
    person: ana,
    refusal: null,
    refusal_text: null,
    groups: ['nx-admins'],
    groups_at: null,
    reasons: [
      {
        group: 'nx-admins',
        role: 'admin',
        role_title: 'Admin',
        rights: ['look', 'manage'],
        everywhere: true,
        project_ids: [],
      },
    ],
    rights: [
      { right: 'look', title: 'See dashboards', everywhere: true, project_ids: [] },
      { right: 'approve', title: 'Approve models', everywhere: false, project_ids: [] },
    ],
    session_count: 1,
  },
  'custom-roles': [
    {
      id: LOGIN,
      key: `custom:${LOGIN}`,
      title: 'Claims builder',
      rights: ['look', 'build'],
      business_units: ['Claims'],
      data_classes: [],
      regions: ['EU'],
      made_by: 'Ana Diaz',
    },
  ],
  'project-labels': [
    { project_id: LOGIN, name: 'Claims', business_unit: 'Claims', data_class: null, region: 'EU' },
  ],
  identity: {
    address: 'https://nx.example.com',
    answer_addresses: [],
    limits: { longest_minutes: 480, idle_minutes: 60 },
    setup_is_open: false,
    providers: [
      {
        id: LOGIN,
        kind: 'oidc',
        name: 'Made-up login',
        address: 'https://login.example.com',
        client_id: 'nx',
        groups_from: 'groups',
        certificates: [],
        ends_soon_at: null,
        people_list: {
          decides: false,
          token_made_at: '2026-12-25T10:00:00Z',
          heard_at: '2026-12-25T11:00:00Z',
          people: 41,
          groups: 3,
        },
      },
    ],
    role_rules: [
      {
        id: LOGIN,
        provider_id: LOGIN,
        group: 'nx-admins',
        role: 'admin',
        role_title: 'Admin',
        project_id: null,
      },
    ],
  },
};

test('the pages for people and roles work with the keyboard and a screen reader', async ({
  page,
}) => {
  await page.route('**/api/v1/security/**', async (route) => {
    const name = new URL(route.request().url()).pathname.replace('/api/v1/security/', '');
    if (name in PLAYED) await route.fulfill({ json: PLAYED[name] });
    else await route.fallback();
  });
  await page.goto('/#/security/people');
  await page.getByRole('button', { name: 'Rights of Ana Diaz' }).focus();
  await expect(page.getByRole('grid', { name: 'Custom roles' })).toBeVisible();
  await expect(page.getByRole('grid', { name: 'Data and region of each project' })).toBeVisible();
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Rights of Ana Diaz' }).press('Enter');
  await expect(page.getByRole('grid', { name: 'What they may do' })).toBeVisible();
  await expectAccessible(page);
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Make a role' }).click();
  await expect(page.getByLabel('Only these regions')).toBeVisible();
  await expectAccessible(page);

  await page.goto('/#/security/sign-in');
  await page.getByRole('button', { name: 'People list' }).click();
  await expect(page.getByRole('button', { name: 'Let the list decide' })).toBeVisible();
  await expectAccessible(page);
});
