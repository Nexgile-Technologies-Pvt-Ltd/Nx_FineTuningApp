import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { BuildsScreen } from './BuildsScreen';
import type { VersionBuilds, VersionForm } from './words';

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

const PATH = '/api/v1/serving/versions/version-1/builds';
const GB = 1024 ** 3;

/** Made up, like all numbers here. */
const form = (bits: number, method: string, more: Partial<VersionForm> = {}): VersionForm => ({
  server: 'llama_cpp',
  bits,
  method,
  is_original: false,
  is_released: false,
  memory_bytes: bits * GB,
  ...more,
});

const builds: VersionBuilds = {
  version_id: 'version-1',
  name: 'v1',
  line_id: 'line-1',
  line_name: 'Expenses',
  project_id: 'project-1',
  is_damaged: false,
  was_loaded: true,
  has_tests: true,
  forms: [
    form(16, 'GGUF', {
      blocked_reason: 'This model needs about 16.0 GB.',
      next_step: 'Use a GPU server.',
    }),
    form(8, 'GGUF Q8_0', {
      is_original: true,
      is_released: true,
      version_id: 'version-1',
      name: 'v1',
      speed: {
        tokens_per_second: 41.5,
        device: 'Sample GPU, 24 GB',
        measured_at: '2026-12-25T09:00:00Z',
      },
    }),
    form(4, 'GGUF Q4_K_M'),
  ],
};

let shown: VersionBuilds;
let answer: { status: number; body: unknown };
let posts: unknown[];

beforeEach(() => {
  shown = builds;
  answer = { status: 202, body: { job_id: '01900000-0000-7000-8000-000000000031' } };
  posts = [];
  window.nx = {
    request: async ({ method, path, body }: { method: string; path: string; body?: string }) => {
      expect(path).toBe(PATH);
      if (method === 'POST') posts.push(JSON.parse(body ?? ''));
      const reply = method === 'GET' ? { status: 200, body: shown } : answer;
      return {
        status: reply.status,
        contentType: reply.status >= 400 ? 'application/problem+json' : 'application/json',
        body: JSON.stringify(reply.body),
      };
    },
  } as unknown as Bridge;
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const open = () =>
  render(
    <MemoryRouter>
      <BuildsScreen params={{ versionId: 'version-1' }} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
const row = async (text: string) =>
  (await screen.findByText(text)).closest('[role="row"], tr') as HTMLElement;

it('shows what each form needs, how fast it is, and why one cannot be made', async () => {
  open();
  const original = await row('8 bits, GGUF Q8_0');
  expect(original.textContent).toContain('41.5 tokens per second on Sample GPU, 24 GB');
  expect(within(original).getByText('Released')).toBeTruthy();
  expect(within(original).queryByRole('button')).toBeNull();
  const small = await row('4 bits, GGUF Q4_K_M');
  expect(small.textContent).toContain('Not made');
  expect(small.textContent).toContain('Not measured');
  expect(screen.getByText(/This model needs about 16.0 GB. Use a GPU server./)).toBeTruthy();
  expect(screen.queryByRole('link', { name: /Compare/ })).toBeNull();
});

it('makes a build and repeats the tests, unless the person does not want them', async () => {
  open();
  const make = await screen.findByRole('button', { name: 'Make a build with 4 bits, GGUF Q4_K_M' });
  fireEvent.click(make);
  const dialog = await screen.findByRole('dialog', { name: 'Make v1 with 4 bits?' });
  expect(within(dialog).getByLabelText('Repeat the tests of v1 with it')).toHaveProperty(
    'checked',
    true,
  );
  shown = {
    ...builds,
    forms: builds.forms.map((it) => (it.bits === 4 ? { ...it, job_id: 'job-1' } : it)),
  };
  fireEvent.click(within(dialog).getByRole('button', { name: 'Make the build' }));
  await waitFor(() => expect(posts).toEqual([{ server: 'llama_cpp', bits: 4, with_tests: true }]));
  expect(await screen.findByText('Being made')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Look at the work' })).toBeTruthy();
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('says that there is nothing to repeat', async () => {
  shown = { ...builds, has_tests: false };
  open();
  fireEvent.click(await screen.findByRole('button', { name: /with 4 bits/ }));
  expect(await screen.findByText('v1 has no finished test.')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Make the build' }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]).toMatchObject({ with_tests: false });
});

it('keeps the dialog open with the reason when the build cannot start', async () => {
  answer = {
    status: 409,
    body: { code: 'serving.build', detail: 'It is there already.', next_step: 'Open it.' },
  };
  open();
  fireEvent.click(await screen.findByRole('button', { name: /with 4 bits/ }));
  fireEvent.click(await screen.findByRole('button', { name: 'Make the build' }));
  expect(await screen.findByText(/It is there already./)).toBeTruthy();
});

it('leads from a build to its version and to the comparison', async () => {
  shown = {
    ...builds,
    forms: builds.forms.map((it) =>
      it.bits === 4 ? { ...it, version_id: 'version-2', name: 'v2' } : it,
    ),
  };
  open();
  const build = await row('4 bits, GGUF Q4_K_M');
  expect(within(build).getByText('Not released')).toBeTruthy();
  expect(within(build).getByRole('link', { name: 'v2' }).getAttribute('href')).toBe(
    '/registry/versions/version-2',
  );
  expect(screen.getByRole('link', { name: /Compare/ }).getAttribute('href')).toBe(
    '/projects/lines/line-1?project=project-1&view=compare&build=version-2',
  );
});

it('makes nothing from files that are gone', async () => {
  shown = { ...builds, is_damaged: true };
  open();
  expect(await screen.findByText('The files of v1 are damaged or were deleted.')).toBeTruthy();
  const make = screen.getByRole('button', { name: /with 4 bits/ });
  fireEvent.click(make);
  expect(screen.queryByRole('dialog')).toBeNull();
});
