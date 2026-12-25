import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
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
 * names are made up. What the engine really answers is in `test_custom_roles.py`, `test_scim.py`,
 * `test_log_export.py` and `test_emergency.py`.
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
const EMERGENCY = {
  id: ANA,
  name: 'Ben Osei',
  signed_in: true,
  place: 'Safe on the second floor',
  why: 'The gateway is down and nobody is there',
  started_at: '2026-12-25T10:00:00Z',
  ends_at: '2026-12-25T11:00:00Z',
  ended_at: '2026-12-25T11:00:00Z',
  ended_because: 'time',
  checked_by: null,
  checked_at: null,
};
const LIMIT = {
  id: ANA,
  kind: 'document',
  project_id: LOGIN,
  days: 400,
  is_law: false,
  why: 'Rule 7 of our policy',
  made_by: 'Ana Diaz',
  from_at: '2026-01-01T10:00:00Z',
  until_at: null,
};
const COMING = {
  since: '2025-11-20T10:00:00Z',
  on: '2026-12-26T10:00:00Z',
  is_held: false,
  question_id: null,
};
const HOLD = {
  id: LOGIN,
  kind: 'project',
  object_name: 'Letters of 2025',
  why: 'Case 12 at the court',
  made_at: '2026-12-01T10:00:00Z',
  made_by: 'Ana Diaz',
  ended_at: null,
  ended_by: null,
  ended_why: null,
  protects_until: null,
};
const DELETION = {
  id: ANA,
  started_at: '2026-12-24T10:00:00Z',
  finished_at: '2026-12-24T10:01:00Z',
  items: 1,
  failed: 0,
  with_rest: 1,
  backups:
    '2 backups of this server can still hold it. The last one goes on 23 January 2027, if a newer complete backup exists then.',
  backups_until: '2027-01-23T10:00:00Z',
  digest: 'ab'.repeat(32),
};
const SERVER_KEY = 'aws:arn:aws:kms:eu-central-1:111122223333:key/made-up';
const PROTECTION = {
  is_encrypted: true,
  key: {
    state: 'no_answer',
    kind: 'AWS KMS',
    name: SERVER_KEY,
    last_yes_at: '2026-12-25T10:00:00Z',
    asked_at: '2026-12-25T10:02:00Z',
    locks_at: '2026-12-25T10:10:00Z',
    locked_at: null,
    problem: 'The key service (AWS KMS) did not answer.',
    next_step: 'Check whether this server can reach it.',
    not_changed: null,
    asks_every_seconds: 60,
    goes_on_seconds: 600,
  },
  keys: [
    { name: SERVER_KEY, since: '2026-12-24T10:00:00Z', until: null },
    {
      name: 'encryption-key (0123456789abcdef)',
      since: '2026-11-01T10:00:00Z',
      until: '2026-12-24T10:00:00Z',
    },
  ],
  regions: ['eu-central-1'],
  parts: [
    {
      id: 'server',
      title: 'This server',
      address: 'nx.example.com',
      region: 'eu-central-1',
      is_known: false,
    },
    {
      id: 'storage',
      title: 'The storage',
      address: 's3.eu-central-1.amazonaws.com',
      region: 'eu-central-1',
      is_known: true,
    },
  ],
  places: [
    {
      rule_id: ANA,
      purpose: 'model_call',
      host: 'bedrock-runtime.eu-central-1.amazonaws.com',
      port: 443,
      note: '',
      region: 'eu-central-1',
      is_known: true,
      managed: false,
    },
    {
      rule_id: LOGIN,
      purpose: 'training_server',
      host: 'gpu1.corp.example',
      port: 22,
      note: '',
      region: null,
      is_known: false,
      managed: false,
    },
  ],
};
const PLAYED: Record<string, unknown> = {
  protection: PROTECTION,
  'protection/scan': [
    {
      title: 'The database',
      address: 'db.corp.example:5432',
      state: 'plain',
      says: 'The database says that 2 of 2 connections are not encrypted.',
    },
    {
      title: 'The storage',
      address: 's3.eu-central-1.amazonaws.com:443',
      state: 'encrypted',
      says: 'It speaks TLSv1.3.',
    },
  ],
  'my-rights': {
    everywhere: ['look', 'manage'],
    projects: [],
    people_sign_in: true,
    on_team_server: true,
  },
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
  emergency: {
    codes: [
      {
        id: LOGIN,
        place: 'Safe on the second floor',
        made_by: 'Ana Diaz',
        made_at: '2026-12-24T10:00:00Z',
        used_at: null,
      },
    ],
    uses: [EMERGENCY],
    lasts_minutes: 60,
    lately: 4,
    lately_days: 30,
    is_often: true,
  },
  'emergency/mine': { use: null, lasts_minutes: 60 },
  [`emergency/uses/${ANA}`]: {
    use: EMERGENCY,
    done: [{ action: 'security.role_rule_added', result: 'succeeded', count: 2 }],
    entries: [
      {
        number: 41,
        at: '2026-12-25T10:05:00Z',
        action: 'security.role_rule_added',
        result: 'succeeded',
        object_type: 'role_rule',
        object_id: 'claims-team',
      },
    ],
    alerts: [{ about: 'security.emergency_started', state: 'sent' }],
  },
  'log-targets': {
    targets: [
      {
        id: LOGIN,
        name: 'Company SIEM',
        kind: 'syslog',
        url: 'tls://siem.example.com:6514',
        internal: true,
        header: 'Authorization',
        short_names: true,
        is_on: true,
        added_at: '2026-12-24T09:00:00Z',
        last_sent_at: '2026-12-22T09:00:00Z',
        waiting_entries: 12400,
        waiting_mb: 9.5,
        oldest_waiting_at: '2026-12-22T09:00:00Z',
        failing_since: '2026-12-22T09:00:00Z',
        problem: 'The other side did not answer.',
        next_step: 'Check whether it runs.',
      },
    ],
    limit_mb: 1000,
  },
  alerts: { place: { host: 'chat.example.com', port: 443 }, not_arrived: 1 },
  'service-accounts': {
    accounts: [
      {
        id: ANA,
        name: 'Night upload',
        what_for: 'Brings the claims of the day',
        role: 'builder',
        role_title: 'Builder',
        project_id: LOGIN,
        project: 'Claims',
        ends_at: '2027-06-30T21:59:59Z',
        has_ended: false,
        owner_id: ANA,
        owner: 'Ben Osei',
        stops_at: '2027-01-08T10:00:00Z',
        made_by: 'Ana Diaz',
        made_at: '2026-12-01T10:00:00Z',
        used_at: '2026-11-01T10:00:00Z',
        is_unused: true,
        is_mine: true,
        keys: [
          {
            id: LOGIN,
            ending: 'w3Xq',
            made_by: 'Ben Osei',
            made_at: '2026-12-01T10:00:00Z',
            ends_at: '2027-03-01T10:00:00Z',
            taken_back: false,
            used_at: null,
            works: true,
          },
        ],
      },
    ],
  },
  retention: {
    limits: [
      LIMIT,
      { ...LIMIT, id: LOGIN, kind: 'log', project_id: null, days: 365, is_law: true },
    ],
    kinds: [
      { kind: 'document', can_end: true, least_days: 1 },
      { kind: 'log', can_end: true, least_days: 90 },
      { kind: 'trace', can_end: false, least_days: 1 },
    ],
    questions: [
      {
        id: LOGIN,
        about: 'in_use',
        kind: 'dataset',
        project_id: LOGIN,
        object_name: 'Answers, version 3',
        reason: 'It is used by run 14. “Claims 3” was trained on it and answers requests now.',
        is_open: true,
        choice: null,
        why: null,
        decided_by: null,
        decided_at: null,
      },
    ],
    next_round_at: '2026-12-26T10:00:00Z',
  },
  'retention/coming': [
    {
      kind: 'document',
      project_id: LOGIN,
      project_name: 'Claims',
      rule: 'Documents of this project: 400 days.',
      items: [
        { ...COMING, id: 'a', name: 'Letters/Letter 1.pdf' },
        { ...COMING, id: 'b', name: 'Letters/Letter 2.pdf', is_held: true },
      ],
      there_are_more: true,
    },
  ],
  'retention/holds': [
    HOLD,
    {
      ...HOLD,
      id: ANA,
      ended_at: '2026-12-24T10:00:00Z',
      ended_by: 'Ben Osei',
      ended_why: 'The case is over',
      protects_until: '2026-12-31T10:00:00Z',
    },
  ],
  'retention/deletions': [DELETION],
  [`retention/deletions/${ANA}`]: [
    {
      position: 1,
      kind: 'document',
      id: 'c',
      name: 'Letters/Letter 0.pdf',
      rule: 'Documents of this project: 400 days. Rule 7 of our policy',
      decided: null,
      state: 'deleted',
      at: '2026-12-24T10:00:00Z',
      left: ['2 rows in version 1 of the dataset “Answers”, which has a time limit of its own.'],
      problem: null,
    },
  ],
};

/** Answers for a team server come from the list above, and all others from the real engine. */
async function playServer(page: Page): Promise<void> {
  await page.route('**/api/v1/security/**', async (route) => {
    const name = new URL(route.request().url()).pathname.replace('/api/v1/security/', '');
    if (name in PLAYED) await route.fulfill({ json: PLAYED[name] });
    else await route.fallback();
  });
}

test('the pages for people and roles work with the keyboard and a screen reader', async ({
  page,
}) => {
  await playServer(page);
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

test('the pages for log export and emergency access work with a screen reader', async ({
  page,
}) => {
  await playServer(page);
  await page.goto('/#/security/log-export');
  await expect(page.getByRole('button', { name: 'Try now' })).toBeVisible();
  await expect(page.getByText('They go to chat.example.com.')).toBeVisible();
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Add a SIEM' }).press('Enter');
  await expect(page.getByLabel('Token', { exact: true })).toBeVisible();
  await expectAccessible(page);
  await page.keyboard.press('Escape');

  await page.getByRole('tab', { name: 'Emergency access' }).click();
  await expect(page.getByRole('button', { name: 'Begin emergency access' })).toBeVisible();
  await expect(page.getByRole('grid', { name: 'Codes for emergency access' })).toBeVisible();
  await expectAccessible(page);
  await page.getByRole('button', { name: /^Open the report about Ben Osei/ }).press('Enter');
  await expect(page.getByRole('grid', { name: 'What happened, added up' })).toBeVisible();
  await expectAccessible(page);
});

test('the page for time limits works with a screen reader', async ({ page }) => {
  await playServer(page);
  await page.goto('/#/security/time-limits');
  const parts = ['How long data stays', 'What goes next', 'Legal holds', 'What was deleted'];
  for (const name of parts) await expect(page.getByRole('grid', { name })).toBeVisible();
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Delete “Answers, version 3”' }).press('Enter');
  await expect(page.getByLabel('Why?')).toBeVisible();
  await expectAccessible(page);
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: /^Open the certificate of/ }).press('Enter');
  await expect(page.getByRole('grid', { name: 'What this certificate names' })).toBeVisible();
  await expectAccessible(page);
});

test('a project under a legal hold cannot be deleted, and a time limit can be set', async ({
  page,
}) => {
  const body = { name: 'Letters of 2025', business_unit: 'Claims', owner_name: 'Ana Diaz' };
  const made = await page.request.post('/api/v1/projects', { data: body });
  expect(made.ok(), await made.text()).toBe(true);
  const { id } = await made.json();

  await page.goto('/#/security/time-limits');
  await expect(page.getByText('Nothing is under a hold')).toBeVisible();
  await page.getByRole('button', { name: 'Add a legal hold' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Project').selectOption(id);
  await dialog.getByLabel('Why?').fill('Case 12 at the court');
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Add the hold' }).click();
  await expect(page.getByRole('grid', { name: 'Legal holds' }).getByText('Protects')).toBeVisible();

  const refused = await page.request.delete(
    `/api/v1/projects/${id}?confirm_name=${encodeURIComponent(body.name)}`,
  );
  expect(refused.status()).toBe(409);
  expect((await refused.json()).detail).toContain('A legal hold protects this project');

  await page.getByRole('button', { name: 'Set a time limit' }).click();
  await dialog.getByLabel('Data').selectOption('document');
  await dialog.getByLabel('How long it stays').fill('400');
  await dialog.getByLabel('Why?').fill('Rule 7 of our policy');
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Set the limit' }).click();
  const limits = page.getByRole('grid', { name: 'How long data stays' });
  await expect(limits.getByText('400 days')).toBeVisible();
  await expect(limits.getByText(/^From /)).toBeVisible(); // after a week
});

test('the page for service accounts works with a screen reader', async ({ page }) => {
  await playServer(page);
  await page.goto('/#/security/service-accounts');
  await expect(page.getByRole('grid', { name: 'Service accounts' })).toBeVisible();
  await expect(page.getByText('Night upload').first()).toBeVisible();
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Open Night upload' }).press('Enter');
  await expect(page.getByRole('grid', { name: 'Keys' })).toBeVisible();
  await expectAccessible(page);
});

test('the page for keys and regions works with a screen reader', async ({ page }) => {
  await playServer(page);
  await page.goto('/#/security/protection');
  const keys = page.getByRole('grid', { name: 'Keys of this server until today' });
  await expect(keys).toBeVisible();
  await page.getByRole('button', { name: 'Look now' }).press('Enter');
  const links = page.getByRole('grid', { name: 'Connections of this server' });
  await expect(links.getByText('Not encrypted', { exact: true })).toBeVisible();
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Say where it is: gpu1.corp.example' }).press('Enter');
  await expect(page.getByLabel('Region', { exact: true })).toBeVisible();
  await expectAccessible(page);
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Change the regions' }).press('Enter');
  await expect(page.getByLabel('This server: which region?')).toBeVisible();
  await expectAccessible(page);
});

test('a password can stay in a vault, from the form to the reference', async ({ page }) => {
  // It plays a HashiCorp Vault on this computer. The engine behind the page is the real one.
  const asked: string[] = [];
  const vault = createServer((request, answer) => {
    asked.push(`${request.method} ${request.url}`);
    const isLogin = request.url === '/v1/auth/approle/login';
    const knows = isLogin || request.headers['x-vault-token'] === 'made-up-session';
    const body = isLogin
      ? { auth: { client_token: 'made-up-session', lease_duration: 3600 } }
      : { data: { data: { user: 'nx', password: 'made-up-password' } } };
    answer.writeHead(knows ? 200 : 403, { 'content-type': 'application/json' });
    answer.end(JSON.stringify(knows ? body : { errors: ['permission denied'] }));
  });
  await new Promise<void>((done) => vault.listen(0, '127.0.0.1', done));
  try {
    const { port } = vault.address() as AddressInfo;
    await page.goto('/#/security/secrets');
    await expect(page.getByText('No vault yet')).toBeVisible();
    await expectAccessible(page);
    await page.getByRole('button', { name: 'Add a vault' }).press('Enter');
    const form = page.getByRole('dialog', { name: 'Add a vault' });
    await expectAccessible(page);
    await form.getByLabel('Name', { exact: true }).fill('claims');
    await form.getByLabel('Address').fill(`http://127.0.0.1:${port}`);
    await expect(form.getByText(`The app may then connect to 127.0.0.1:${port}.`)).toBeVisible();
    await form.getByLabel('Role ID').fill('made-up-role');
    await form.getByLabel('Secret ID').fill('made-up-login');
    await form.getByLabel('Only what begins with').fill('claims');
    await form.getByLabel('A secret to test with').fill('claims/crm#password');
    await form.getByLabel('A secret to test with').press('Enter');
    const row = page.getByRole('row', { name: /^claims HashiCorp Vault/ });
    await expect(row.getByText('vault:claims/claims/crm#password')).toBeVisible();
    await expect(row.getByText('Works')).toBeVisible();
    expect(asked).toEqual(['POST /v1/auth/approle/login', 'GET /v1/secret/data/claims/crm']);
    await expectAccessible(page);

    await page.getByRole('button', { name: 'Test claims' }).click();
    await expect(page.getByRole('dialog', { name: 'The vault works' })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByText('made-up-password')).toHaveCount(0);

    await page.getByRole('button', { name: 'Remove claims' }).click();
    await page.getByRole('alertdialog').getByRole('button', { name: 'Remove' }).click();
    await expect(page.getByText('No vault yet')).toBeVisible();
  } finally {
    vault.close();
  }
});
