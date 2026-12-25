import { expect, type Page, test } from '@playwright/test';
import type { ServerSignIn, ServersState, TeamServer } from '../src/preload/contract';
import { checkScreen } from './wcag';

/**
 * What the desktop window shows of a team server, against what a program can check of WCAG 2.2
 * level A and AA (NFR-15). A browser has no team servers, so the part of the app that knows them
 * is played here. The real sign-in is tested in `src/main/e2e/team-server.spec.ts`.
 */

const HERE = '01900000-0000-7000-8000-000000000001';
const WORKSPACES = '/#/desktop/workspaces';

const server: TeamServer = {
  id: HERE,
  isManaged: false,
  name: 'Sample team',
  address: 'https://nx.example.com',
  version: '0.1.0',
  signIn: 'people',
  isSignedIn: true,
  person: 'Ana (made up)',
  endsAt: null,
};
const other: TeamServer = {
  ...server,
  id: '01900000-0000-7000-8000-000000000002',
  isManaged: true,
  name: 'Sample team with a name that is a good deal longer than the others',
  isSignedIn: false,
  person: null,
};

async function play(page: Page, change: Partial<ServersState>): Promise<void> {
  const state: ServersState = {
    current: HERE,
    servers: [server, other],
    signIn: null,
    copyOf: null,
    ...change,
  };
  await page.addInitScript((played) => {
    const nothing = async () => {};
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
        servers: {
          state: async () => played,
          onState: () => () => {},
          use: nothing,
          signIn: nothing,
          cancelSignIn: nothing,
        },
      },
    });
  }, state);
}

test('the list of servers, and the warning before a session ends', async ({ page }) => {
  const endsAt = new Date(Date.now() + 5 * 60_000).toISOString();
  await play(page, { servers: [{ ...server, endsAt }, other] });
  expect(await checkScreen(page, WORKSPACES)).toEqual([]);
  await expect(page.getByRole('heading', { name: 'Team servers' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Sign in again' })).toBeVisible();
});

test('a server that does not answer', async ({ page }) => {
  await play(page, { copyOf: '2026-12-25T09:00:00Z' });
  expect(await checkScreen(page, WORKSPACES)).toEqual([]);
  await expect(page.getByText('“Sample team” does not answer')).toBeVisible();
});

const step = (now: ServerSignIn['step'], more: Partial<ServerSignIn> = {}): ServerSignIn => ({
  server: HERE,
  step: now,
  logins: [],
  needsSetup: false,
  url: null,
  problem: null,
  ...more,
});
const STEPS: ReadonlyArray<ServerSignIn> = [
  step('ended'),
  step('choose', {
    logins: [
      { id: 'a', name: 'Sample login' },
      { id: 'b', name: 'Another login' },
    ],
  }),
  step('browser'),
  step('code', { url: 'https://nx.example.com/login?state=made-up' }),
  step('key'),
  step('failed', {
    problem: {
      status: 503,
      code: 'desktop.server_away',
      detail: '“Sample team” does not answer.',
      next_step: 'Check the network, and try again.',
    },
  }),
];

for (const signIn of STEPS) {
  test(`the dialog for signing in, step "${signIn.step}"`, async ({ page }) => {
    await play(page, { signIn });
    expect(await checkScreen(page, WORKSPACES)).toEqual([]);
    await expect(page.getByRole('dialog', { name: 'Sign in to “Sample team”' })).toBeVisible();
  });
}
