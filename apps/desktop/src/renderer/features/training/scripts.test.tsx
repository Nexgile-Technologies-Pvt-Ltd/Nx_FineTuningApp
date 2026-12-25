import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useParams, useSearchParams } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import type { FeatureRoute } from '../../app/feature';
import feature from './feature';

// Made-up scripts, holes and people.
const PROJECT = '01900000-0000-7000-8000-000000000001';
const SCRIPT = '01900000-0000-7000-8000-0000000000c1';
const BASE = '/api/v1/training';

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

type Answer = [status: number, body: unknown];
type Answers = Record<string, (body: unknown) => Answer>;

function playEngine(answers: Answers) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const place = path.replace(BASE, '').split('?')[0] ?? '';
    const answer = answers[`${method} ${place}`];
    const parsed = typeof body === 'string' && body.startsWith('{') ? JSON.parse(body) : body;
    const [status, result] = answer?.(parsed) ?? [404, {}];
    return {
      status,
      contentType: status >= 400 ? 'application/problem+json' : 'application/json',
      body: status === 204 ? '' : JSON.stringify(result),
    };
  });
  window.nx = { request } as unknown as NonNullable<typeof window.nx>;
  return request;
}

function Screen({ route }: { route: FeatureRoute }) {
  const params = useParams() as Record<string, string>;
  const [query] = useSearchParams();
  return <route.screen params={params} query={query} />;
}

function open(path: string) {
  const router = createMemoryRouter(
    feature.routes.map((route) => ({ path: route.path, element: <Screen route={route} /> })),
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />);
}

const rule = {
  allowed: false,
  max_gpus: 1,
  block_from: 'high',
  block_unchecked: true,
  changed_by: null,
  changed_at: null,
};

function script(values: Record<string, unknown> = {}) {
  return {
    id: SCRIPT,
    project_id: PROJECT,
    name: 'Sample trainer',
    digest: `sha256:${'a'.repeat(64)}`,
    entry: 'train.py',
    gpus: 1,
    silence_minutes: 15,
    wheels: [{ name: 'madeup-tool', version: '1.0' }],
    holes: [
      {
        package: 'madeup-tool',
        version: '1.0',
        id: 'CVE-2099-0001',
        level: 'high',
        summary: 'A made-up hole.',
        fixed_in: ['1.1'],
      },
    ],
    checked_at: '2026-12-25T09:00:00Z',
    check_problem: null,
    added_by: 'Local user',
    added_at: '2026-12-25T09:00:00Z',
    problems: [
      {
        code: 'training.script_has_holes',
        detail:
          'madeup-tool 1.0 has a known security hole (CVE-2099-0001, high). It is fixed in 1.1.',
        next_step: 'Put a fixed version of the dependency into the package, and add it again.',
      },
    ],
    run_file_lines: `script:\n  name: "Sample trainer"\n  digest: sha256:${'a'.repeat(64)}\n  gpus: 1\n`,
    ...values,
  };
}

it('says that custom scripts are off, and shows a blocked script with its holes in words', async () => {
  playEngine({ [`GET /projects/${PROJECT}/scripts`]: () => [200, { scripts: [script()], rule }] });
  open(`/training/scripts?project=${PROJECT}`);
  expect(await screen.findByText('Custom scripts are turned off in this workspace.')).toBeTruthy();
  const table = screen.getByRole('grid', { name: 'Custom scripts' });
  expect(within(table).getByText('Sample trainer')).toBeTruthy();
  expect(within(table).getByText('1 hole, the worst: high')).toBeTruthy();
  // The state is a word, not only a colour.
  expect(within(table).getByText('Blocked')).toBeTruthy();
});

it('opens a script with the reason it cannot run, its holes and the lines for a run file', async () => {
  const request = playEngine({
    [`GET /projects/${PROJECT}/scripts`]: () => [200, { scripts: [script()], rule }],
    [`POST /scripts/${SCRIPT}/check`]: () => [200, script({ holes: [], problems: [] })],
  });
  open(`/training/scripts?project=${PROJECT}`);
  fireEvent.click(await screen.findByText('Sample trainer'));
  const dialog = await screen.findByRole('dialog', { name: 'Sample trainer' });
  expect(within(dialog).getByText(/fixed in 1\.1/)).toBeTruthy();
  const holes = within(dialog).getByRole('grid', { name: 'Known security holes' });
  expect(within(holes).getByText('High')).toBeTruthy();
  expect(within(dialog).getByText(/digest: sha256:a{64}/)).toBeTruthy();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Check for holes again' }));
  await waitFor(() => expect(within(dialog).getByText('None known.')).toBeTruthy());
  expect(request.mock.calls.some(([call]) => call.path.endsWith(`/scripts/${SCRIPT}/check`))).toBe(
    true,
  );
});

it('sends the rule that the admin chose', async () => {
  const sent = vi.fn((_body: unknown): Answer => [200, { ...rule, allowed: true, max_gpus: 2 }]);
  playEngine({
    [`GET /projects/${PROJECT}/scripts`]: () => [200, { scripts: [], rule }],
    'PUT /script-rule': sent,
  });
  open(`/training/scripts?project=${PROJECT}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Change the rule' }));
  const dialog = await screen.findByRole('dialog', { name: 'Rule for custom scripts' });
  fireEvent.click(within(dialog).getByLabelText('Allow custom scripts'));
  fireEvent.change(within(dialog).getByLabelText(/Most GPUs for one script/), {
    target: { value: '2' },
  });
  fireEvent.change(within(dialog).getByLabelText(/Known holes that block a script/), {
    target: { value: 'critical' },
  });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save the rule' }));
  await waitFor(() => expect(sent).toHaveBeenCalled());
  expect(sent.mock.calls[0]?.[0]).toEqual({
    allowed: true,
    max_gpus: 2,
    block_from: 'critical',
    block_unchecked: true,
  });
});

it('says when a project has no scripts', async () => {
  playEngine({ [`GET /projects/${PROJECT}/scripts`]: () => [200, { scripts: [], rule }] });
  open(`/training/scripts?project=${PROJECT}`);
  expect(await screen.findByText('This project has no custom scripts')).toBeTruthy();
});

it('says why the engine cannot list the scripts', async () => {
  playEngine({
    [`GET /projects/${PROJECT}/scripts`]: () => [
      422,
      {
        type: 'about:blank',
        title: 'Refused',
        status: 422,
        code: 'training.made_up',
        detail: 'A made-up refusal.',
        next_step: 'Try it again later.',
      },
    ],
  });
  open(`/training/scripts?project=${PROJECT}`);
  expect(await screen.findByText('A made-up refusal.')).toBeTruthy();
});

it('names the script on the page of its run, and offers no fork', async () => {
  const run = {
    id: '01900000-0000-7000-8000-0000000000f9',
    launch_id: null,
    search_id: null,
    project_id: PROJECT,
    line_id: '01900000-0000-7000-8000-000000000011',
    name: 'Custom run',
    model_id: 'sample-tiny-student',
    model_name: 'Sample Tiny Student',
    method_name: 'LoRA',
    weights_bits: 16,
    dataset_version_ids: ['v1'],
    dataset_names: ['Sample claims, version 1'],
    state: 'succeeded',
    code: 'finished',
    reason: null,
    next_step: null,
    parent_run_id: null,
    parent_step: null,
    changes: {},
    repeats_run_id: null,
    has_result: true,
    has_adapter: true,
    start_from_run_id: null,
    loading: null,
    server_step: null,
    connected: true,
    estimate: null,
    price_per_hour_micros: null,
    price_currency: null,
    estimate_id: null,
    verdict_id: null,
    version_id: null,
    custom: true,
    script_name: 'Sample trainer',
    created_at: '2026-12-25T09:00:00Z',
    started_at: '2026-12-25T09:00:01Z',
    ended_at: '2026-12-25T09:10:00Z',
    sample: true,
  };
  playEngine({
    [`GET /runs/${run.id}`]: () => [200, run],
    [`GET /runs/${run.id}/events`]: () => [200, { events: [], next_seq: 1, ended: true }],
    [`GET /runs/${run.id}/files`]: () => [200, []],
  });
  open(`/training/runs/${run.id}`);
  expect(await screen.findByText(/Trained by the custom script “Sample trainer”/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Fork run' })).toBeNull();
});
