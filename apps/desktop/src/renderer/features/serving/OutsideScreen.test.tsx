import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { RightsProvider } from '../../app/rights';
import { OutsideScreen } from './OutsideScreen';
import type { OutsideCopy, OutsidePlace } from './words';

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

const API = '/api/v1/serving';
const DIGEST = 'ab12cd34ef56'.padEnd(64, '0');

/** Made up, like all names and numbers here. */
const cluster: OutsidePlace = {
  id: 'place-1',
  name: 'Our cluster',
  kind: 'kubernetes',
  region: 'own-data-centre',
  gpu: 'SAMPLE GPU',
  copies: 1,
};
const amazon: OutsidePlace = {
  id: 'place-2',
  name: 'Bedrock',
  kind: 'bedrock',
  region: 'us-east-1',
  gpu: 'Bedrock custom model unit',
  copies: 0,
};
const copy: OutsideCopy = {
  id: 'copy-1',
  line_id: 'line-1',
  line_name: 'Expenses',
  project_id: 'project-1',
  version_id: 'version-1',
  version_name: 'v1',
  place_id: 'place-1',
  place_kind: 'kubernetes',
  place_name: 'Our cluster',
  region: 'own-data-centre',
  name: 'nx-0123',
  state: 'ready',
  answers: true,
  digest: DIGEST,
  files: [{ name: 'model.safetensors', sha256: '1'.repeat(64), size: 2_000_000 }],
  things: ['deployment: nx-0123'],
  cost_is_known: true,
  sent_at: '2026-12-25T09:00:00Z',
  ready_at: '2026-12-25T09:05:00Z',
  differences: [],
  left: [],
};
const forecast: Schemas['SendForecast'] = {
  version_name: 'v1',
  place: cluster,
  can_send: true,
  findings: [],
  size_bytes: 5_000_000_000,
  addresses: [{ host: 'cluster.example', port: 6443, for_questions: true }],
  hourly_micros: 1_250_000,
  currency: 'EUR',
  is_always_paid: true,
};
const needs: Schemas['PlaceNeeds'] = {
  addresses: [
    { host: 'cluster.example', port: 6443, for_questions: false },
    { host: 'cluster.example', port: 6443, for_questions: true },
  ],
  documents: [{ title: 'A role for the cluster', text: 'kind: Role' }],
};
const line = { line_id: 'line-1', line_name: 'Expenses', project_id: 'p', project_name: 'Claims' };
const choice = { status: 'released', is_live: false };

let answers: Record<string, unknown>;
let sent: { method: string; path: string; body: unknown }[];

beforeEach(() => {
  sent = [];
  answers = {
    [`GET ${API}/places`]: { items: [cluster, amazon] },
    [`GET ${API}/outside`]: { items: [copy] },
    [`GET ${API}/lines`]: { items: [line] },
    [`GET ${API}/lines/line-1`]: {
      ...line,
      choices: [
        { ...choice, version_id: 'version-1', name: 'v1', is_live: true, blocked_reason: 'Live.' },
        { ...choice, version_id: 'version-2', name: 'v2', blocked_reason: 'It has no release.' },
      ],
      switches: [],
    },
    [`GET ${API}/versions/version-1/places/place-1`]: forecast,
    [`POST ${API}/versions/version-1/outside`]: { copy_id: 'copy-2' },
    [`POST ${API}/places/needs`]: needs,
    [`POST ${API}/places`]: {},
  };
  window.nx = {
    request: async ({ method, path, body }: { method: string; path: string; body?: string }) => {
      if (method !== 'GET') sent.push({ method, path, body: body ? JSON.parse(body) : null });
      const found = answers[`${method} ${path}`] ?? { job_id: 'job-1' };
      const isProblem = typeof found === 'object' && 'code' in found;
      return {
        status: isProblem ? 409 : 200,
        contentType: isProblem ? 'application/problem+json' : 'application/json',
        body: JSON.stringify(found),
      };
    },
  } as unknown as Bridge;
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const open = (path = '/serving/outside', rights: readonly Schemas['Right'][] | null = null) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <RightsProvider mine={rights && { everywhere: [...rights], projects: [] }}>
        <OutsideScreen params={{}} query={new URLSearchParams()} />
      </RightsProvider>
    </MemoryRouter>,
  );
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const row = async (text: string) =>
  (await screen.findByText(text)).closest('[role="row"], tr') as HTMLElement;

it('shows where a version runs, with its digest, and everything that is written down', async () => {
  open();
  const shown = await row('v1');
  expect(shown.textContent).toContain('Our cluster');
  expect(shown.textContent).toContain('Kubernetes cluster, own-data-centre');
  expect(within(shown).getByText('Answers')).toBeTruthy();
  expect(within(shown).getByText('ab12cd34ef56')).toBeTruthy();
  press('Details of v1 at “Our cluster”');
  const details = await screen.findByRole('dialog', { name: 'v1 at “Our cluster”' });
  expect(within(details).getByText(DIGEST)).toBeTruthy();
  expect(within(details).getByText('1'.repeat(64))).toBeTruthy();
  expect(within(details).getByText('deployment: nx-0123')).toBeTruthy();
});

it('says in words when somebody has changed the copy, and when something is left', async () => {
  answers[`GET ${API}/outside`] = {
    items: [
      {
        ...copy,
        answers: false,
        closed_because: 'Somebody has changed the files of this copy at the place.',
        differences: ['“model.safetensors” was changed: its digest is another one.'],
      },
      { ...copy, id: 'copy-2', version_name: 'v2', state: 'left', left: ['The secret “nx-9”.'] },
      { ...copy, id: 'copy-3', version_name: 'v3', state: 'removed' },
    ],
  };
  open();
  const changed = await row('v1');
  expect(within(changed).getByText('Closed')).toBeTruthy();
  expect(changed.textContent).toContain('Somebody has changed the files');
  const left = await row('v2');
  expect(left.textContent).toContain('Not completely removed');
  expect(left.textContent).toContain('Still there: The secret “nx-9”.');
  press('I look after what is left of v2 at “Our cluster”');
  await waitFor(() =>
    expect(sent).toEqual([{ method: 'DELETE', path: `${API}/outside/copy-2`, body: null }]),
  );
  // What was removed is only shown when somebody asks for it.
  expect(screen.queryByText('v3')).toBeNull();
  press('Show 1 removed');
  expect(await screen.findByText('v3')).toBeTruthy();
});

it('removes a copy only after a question, and checks one at once', async () => {
  open();
  await row('v1');
  press('Check v1 at “Our cluster”');
  await waitFor(() => expect(sent).toHaveLength(1));
  press('Remove v1 at “Our cluster”');
  const question = await screen.findByRole('alertdialog');
  expect(question.textContent).toContain('It stops answering at once.');
  expect(sent).toHaveLength(1);
  fireEvent.click(within(question).getByRole('button', { name: 'Remove it there' }));
  await waitFor(() => expect(sent).toHaveLength(2));
  expect(sent.map((it) => it.path)).toEqual([
    `${API}/outside/copy-1/check`,
    `${API}/outside/copy-1/remove`,
  ]);
});

it('says that agents still use a copy, and removes it when the user stays with it', async () => {
  const remove = `${API}/outside/copy-1/remove`;
  answers[`POST ${remove}`] = {
    code: 'serving.copy_used',
    detail: 'Agents still use this copy.',
    next_step: 'Change the policy first.',
  };
  open();
  await row('v1');
  press('Remove v1 at “Our cluster”');
  const question = await screen.findByRole('alertdialog');
  fireEvent.click(within(question).getByRole('button', { name: 'Remove it there' }));
  expect(await within(question).findByText('Agents still use this copy.')).toBeTruthy();
  answers[`POST ${remove}`] = { job_id: 'job-1' };
  fireEvent.click(within(question).getByRole('button', { name: 'Remove it anyway' }));
  await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
  expect(sent.map((it) => it.path)).toEqual([remove, `${remove}?even_if_used=true`]);
});

const choose = async (label: string, value: string) => {
  const field = await screen.findByLabelText<HTMLSelectElement>(label);
  await waitFor(() => expect([...field.options].map((it) => it.value)).toContain(value));
  fireEvent.change(field, { target: { value } });
};

it('sends a released version, and shows before what goes where and what it costs', async () => {
  open('/serving/outside?line=line-1');
  await choose('Version', 'version-1');
  const dialog = screen.getByRole('dialog');
  expect(within(dialog).getByRole<HTMLOptionElement>('option', { name: /v2/ }).disabled).toBe(true);
  expect(await within(dialog).findByText(/5 GB go to cluster.example/)).toBeTruthy();
  expect(dialog.textContent).toContain('€1.25 for each hour, also without questions');
  expect(dialog.textContent).toContain('go to own-data-centre');
  press('Send v1 to “Our cluster”');
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.body).toEqual({ place_id: 'place-1', cost_is_fine: false });
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
});

it('asks for a confirmation when nobody knows the price', async () => {
  answers[`GET ${API}/versions/version-1/places/place-1`] = {
    ...forecast,
    hourly_micros: null,
    price_unknown_because: 'There is no price for SAMPLE GPU.',
  };
  open('/serving/outside?line=line-1');
  await choose('Version', 'version-1');
  expect(await screen.findByText(/There is no price for SAMPLE GPU/)).toBeTruthy();
  press(/^Send v1/);
  expect(sent).toEqual([]);
  fireEvent.click(screen.getByLabelText(/I know what it costs there/));
  press(/^Send v1/);
  await waitFor(() => expect(sent[0]?.body).toEqual({ place_id: 'place-1', cost_is_fine: true }));
});

it('names the rule of a place that does not take the version, with its link', async () => {
  answers[`GET ${API}/versions/version-1/places/place-2`] = {
    ...forecast,
    place: amazon,
    can_send: false,
    findings: [
      {
        problem: 'Amazon Bedrock takes only whole models. This version is an adapter.',
        next_step: 'Send it to a cluster.',
        link: 'https://docs.aws.amazon.com/made-up',
        stops: true,
      },
    ],
  };
  open('/serving/outside?line=line-1');
  await choose('Version', 'version-1');
  await choose('Place', 'place-2');
  expect(await screen.findByText(/takes only whole models/)).toBeTruthy();
  expect(screen.getByText('Send it to a cluster.')).toBeTruthy();
  const rule = screen.getByRole('link', { name: 'Read the rule of the place' });
  expect(rule.getAttribute('href')).toBe('https://docs.aws.amazon.com/made-up');
  press(/^Send v1/);
  expect(sent).toEqual([]);
});

const type = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

it('adds a cluster, and shows the addresses and permissions before it saves', async () => {
  open();
  await row('Bedrock');
  press('Add a place');
  await screen.findByLabelText('Name');
  press('Next: what it needs');
  expect(await screen.findByText('Enter the token.')).toBeTruthy();
  expect(sent).toEqual([]);

  type('Name', 'Second cluster');
  type('Address of the Kubernetes API', 'https://cluster.example:6443');
  type('Namespace', 'models');
  type('Where the cluster is', 'own-data-centre');
  type('Token of the account', 'made-up-token');
  type(/^Only on computers with these labels/, 'gpu=l4\n');
  press('Next: what it needs');
  expect(await screen.findByText('cluster.example:6443')).toBeTruthy();
  expect(screen.getByText('kind: Role')).toBeTruthy();
  const settings = {
    kind: 'kubernetes',
    api: 'https://cluster.example:6443',
    certificate: null,
    namespace: 'models',
    region: 'own-data-centre',
    gpus: 1,
    gpu_resource: 'nvidia.com/gpu',
    gpu_name: null,
    storage_class: null,
    memory: '32Gi',
    node_labels: { gpu: 'l4' },
  };
  // The token is not in the first question.
  expect(sent).toEqual([{ method: 'POST', path: `${API}/places/needs`, body: settings }]);
  press('Allow and save');
  await waitFor(() => expect(sent).toHaveLength(2));
  expect(sent[1]?.body).toEqual({ name: 'Second cluster', settings, secret: 'made-up-token' });
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
});

it('changes an account at Amazon, and keeps its key when nobody enters a new one', async () => {
  const settings = {
    kind: 'bedrock',
    region: 'us-east-1',
    bucket: 'made-up',
    folder: 'nx-models',
    service_role: 'arn:aws:iam::000000000000:role/made-up',
    key_id: 'AKIAMADEUPMADEUP',
    profile: null,
    role: null,
    external_id: null,
  };
  answers[`GET ${API}/places/place-2`] = { ...amazon, settings, addresses: [] };
  open();
  await row('Bedrock');
  press('Change “Bedrock”');
  expect((await screen.findByLabelText<HTMLInputElement>('S3 bucket')).value).toBe('made-up');
  expect(screen.queryByLabelText('Amazon SageMaker')).toBeNull(); // The kind cannot change.
  type('S3 bucket', 'another');
  press('Next: what it needs');
  await screen.findByText('kind: Role');
  press('Allow and save');
  await waitFor(() => expect(sent).toHaveLength(2));
  expect(sent[1]).toEqual({
    method: 'PUT',
    path: `${API}/places/place-2`,
    body: { name: 'Bedrock', settings: { ...settings, bucket: 'another' }, secret: null },
  });
});

it('names the permissions that an account lacks', async () => {
  answers[`POST ${API}/places/place-1/try`] = { missing_rights: ['create pods'] };
  answers[`POST ${API}/places/place-2/try`] = { missing_rights: [] };
  open();
  await row('Bedrock');
  press('Try the account of “Our cluster”');
  expect(await screen.findByText(/lacks a permission: create pods/)).toBeTruthy();
  press('Try the account of “Bedrock”');
  expect(await screen.findByText('The account of “Bedrock” works.')).toBeTruthy();
});

it('leaves out what a person may not do', async () => {
  open('/serving/outside', ['look']);
  await row('v1');
  expect(screen.getByRole('button', { name: /^Details of v1/ })).toBeTruthy();
  for (const name of [/^Remove v1/, /^Check v1/, 'Send a version', 'Add a place', /^Forget/]) {
    expect(screen.queryByRole('button', { name })).toBeNull();
  }
});

it('begins with an empty list, and tells what to do first', async () => {
  answers[`GET ${API}/places`] = { items: [] };
  answers[`GET ${API}/outside`] = { items: [] };
  open();
  expect(await screen.findByText('No copy at another place')).toBeTruthy();
  expect(await screen.findByText('No place yet')).toBeTruthy();
  expect(screen.getByText('Add a place first.')).toBeTruthy();
});
