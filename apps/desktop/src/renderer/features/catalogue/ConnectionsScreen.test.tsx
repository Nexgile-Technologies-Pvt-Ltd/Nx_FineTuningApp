import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { ConnectionsScreen } from './ConnectionsScreen';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

// Every model, name and address in this file is made up.
const kinds = [
  {
    kind: 'anthropic',
    title: 'Sample Provider',
    base_url: 'https://api.example.com',
    path: 'direct:sample',
    source_url: 'https://example.com/docs',
    read_on: '2026-12-25',
  },
  {
    kind: 'compatible',
    title: 'Another service',
    base_url: null,
    path: null,
    source_url: 'https://example.com/docs',
    read_on: '2026-12-25',
  },
];
const connection = {
  id: 'c1',
  name: 'Sample connection',
  kind: 'compatible',
  base_url: 'https://models.example.com/v1',
  path: 'direct:sample',
  gpu: null as string | null,
  gpu_count: 1,
  max_parallel: 4,
  models: [{ model_id: 'sample-open', service_name: 'sample/open' }],
  has_key: true,
  address_allowed: true,
  address_internal: true,
  created_at: '2026-12-25T09:00:00Z',
  updated_at: '2026-12-25T09:00:00Z',
};
const models = {
  items: [
    { id: 'sample-open', name: 'Sample Open', provider: null },
    { id: 'sample-hosted', name: 'Sample Hosted', provider: 'anthropic' },
  ],
};

interface Sent {
  method: string;
  path: string;
  body: Record<string, unknown> | null;
}

function playEngine(connections: unknown[], more: Record<string, [number, unknown]> = {}) {
  const sent: Sent[] = [];
  const answers: Record<string, [number, unknown]> = {
    'GET /llm/connections': [200, { connections, kinds }],
    'GET /catalogue/models': [200, models],
    'GET /llm/answers': [200, { count: 1, keep_days: 30 }],
    ...more,
  };
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const plain = path.split('?')[0]?.replace('/api/v1', '') ?? '';
    if (method !== 'GET') sent.push({ method, path: plain, body: body ? JSON.parse(body) : null });
    const [status, value] = answers[`${method} ${plain}`] ?? [
      404,
      { code: 'test.no_answer', detail: `${method} ${path}`, next_step: 'Add an answer.' },
    ];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request } as unknown as Bridge;
  return sent;
}

function show() {
  render(
    <MemoryRouter>
      <ConnectionsScreen />
    </MemoryRouter>,
  );
}

afterEach(() => {
  cleanup();
  window.nx = undefined as never;
});

it('explains the empty list, and adds a known service with only a name and a key', async () => {
  const sent = playEngine([], { 'POST /llm/connections': [201, connection] });
  show();
  await screen.findByText('No connections yet');
  fireEvent.click(screen.getAllByRole('button', { name: 'Add connection' })[0] as HTMLElement);
  const form = within(await screen.findByRole('dialog'));
  form.getByText('It offers 1 model of the catalogue: Sample Hosted.');
  fireEvent.click(form.getByRole('button', { name: 'Add connection' }));
  await form.findByText('Enter the key of the service.');
  expect(sent).toEqual([]);
  fireEvent.change(form.getByLabelText('Name'), { target: { value: 'Mine' } });
  const key = form.getByLabelText('Key');
  expect(key.getAttribute('type')).toBe('password');
  fireEvent.change(key, { target: { value: 'sample-key' } });
  fireEvent.click(form.getByLabelText('Let the app send questions to api.example.com'));
  fireEvent.click(form.getByRole('button', { name: 'Add connection' }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.body).toMatchObject({
    name: 'Mine',
    kind: 'anthropic',
    key: 'sample-key',
    models: null,
    base_url: null,
    allow_address: true,
  });
});

it('changes a server of the user without asking for the key again', async () => {
  const sent = playEngine([connection], { 'PUT /llm/connections/c1': [200, connection] });
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Change “Sample connection”' }));
  const form = within(await screen.findByRole('dialog'));
  form.getByText('Leave it empty to keep the key that is there.');
  const allowed = 'Let the app send questions to models.example.com';
  expect(form.getByLabelText<HTMLInputElement>(allowed).checked).toBe(true);
  fireEvent.click(form.getByRole('button', { name: 'Add another model' }));
  fireEvent.click(form.getByRole('button', { name: 'Save connection' }));
  await form.findByText('Choose the model and enter its name in each row.');
  expect(sent).toEqual([]);
  fireEvent.click(form.getByRole('button', { name: 'Remove model 2' }));
  fireEvent.change(form.getByLabelText('Name of model 1 at the service'), {
    target: { value: 'sample/new' },
  });
  fireEvent.click(form.getByRole('button', { name: 'Save connection' }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.body).toMatchObject({
    key: null,
    allow_address: true,
    internal: true,
    models: [{ model_id: 'sample-open', service_name: 'sample/new' }],
  });
});

it('asks for the GPU of a server that is paid by the hour', async () => {
  const sent = playEngine([connection], { 'PUT /llm/connections/c1': [200, connection] });
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Change “Sample connection”' }));
  const form = within(await screen.findByRole('dialog'));
  const save = () => fireEvent.click(form.getByRole('button', { name: 'Save connection' }));
  const type = (label: string, value: string) =>
    fireEvent.change(form.getByLabelText(label), { target: { value } });
  const buying = () => form.getByLabelText<HTMLInputElement>(/^Way of buying/).value;
  expect(buying()).toBe('direct:sample');
  type('How it is paid', 'hours');
  expect(buying()).toBe('own_gpu:');
  type('Number of GPUs', '0');
  save();
  await form.findByText('Enter own_gpu: and a name, for example own_gpu:company-server.');
  form.getByText('Enter the GPU as in the price book.');
  form.getByText('Enter a whole number from 1 to 64.');
  expect(sent).toEqual([]);
  type('Way of buying', 'own_gpu:sample-server');
  type('GPU', ' sample-gpu ');
  type('Number of GPUs', '2');
  save();
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.body).toMatchObject({
    path: 'own_gpu:sample-server',
    gpu: 'sample-gpu',
    gpu_count: 2,
  });
});

it('sends no GPU for a server on this computer, and knows it again', async () => {
  const rented = { ...connection, path: 'own_gpu:sample-server', gpu: 'sample-gpu', gpu_count: 2 };
  const here = { ...connection, id: 'c2', name: 'Here', path: 'own_gpu:local' };
  const sent = playEngine([rented, here], { 'PUT /llm/connections/c1': [200, here] });
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Change “Here”' }));
  let form = within(await screen.findByRole('dialog'));
  expect(form.getByLabelText<HTMLSelectElement>('How it is paid').value).toBe('here');
  expect(form.queryByLabelText(/^Way of buying/)).toBeNull();
  fireEvent.click(form.getByRole('button', { name: 'Cancel' }));

  fireEvent.click(await screen.findByRole('button', { name: 'Change “Sample connection”' }));
  form = within(await screen.findByRole('dialog'));
  expect(form.getByLabelText<HTMLInputElement>('GPU').value).toBe('sample-gpu');
  fireEvent.change(form.getByLabelText('How it is paid'), { target: { value: 'here' } });
  fireEvent.click(form.getByRole('button', { name: 'Save connection' }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.body).toMatchObject({ path: 'own_gpu:local', gpu: null, gpu_count: null });
});

it('says what a check found', async () => {
  const missing = [{ model_id: 'sample-open', service_name: 'sample/open' }];
  const found = { works: true, detail: 'The key works.', next_step: 'Check the names.', missing };
  playEngine([connection], { 'POST /llm/connections/c1/check': [200, found] });
  show();
  screen.getByText('Loading connections');
  await screen.findByText('Ready');
  fireEvent.click(screen.getByRole('button', { name: 'Check “Sample connection”' }));
  await screen.findByText('“Sample connection” answers');
  screen.getByText('sample-open, entered as sample/open');
});

it('shows in words what is missing, and removes only after a question', async () => {
  const closed = { ...connection, address_allowed: false };
  const sent = playEngine([closed], { 'DELETE /llm/connections/c1': [200, null] });
  show();
  await screen.findByText('Address not allowed yet');
  fireEvent.click(screen.getByRole('button', { name: 'Remove “Sample connection”' }));
  const question = within(await screen.findByRole('alertdialog'));
  expect(sent).toEqual([]);
  fireEvent.click(question.getByRole('button', { name: 'Remove connection' }));
  await waitFor(() => expect(sent.map((one) => one.method)).toEqual(['DELETE']));
});

it('shows an error with its next step', async () => {
  const error = { code: 'x', detail: 'The workspace is busy.', next_step: 'Try again.' };
  playEngine([], { 'GET /llm/connections': [503, error] });
  show();
  await screen.findByText(/The workspace is busy/);
  screen.getByRole('button', { name: 'Try again' });
});

it('forgets the kept answers', async () => {
  const sent = playEngine([connection], {
    'DELETE /llm/answers': [200, { count: 0, keep_days: 30 }],
  });
  show();
  await screen.findByText(/Now it keeps 1 answer\./);
  fireEvent.click(screen.getByRole('button', { name: 'Forget kept answers' }));
  const question = within(await screen.findByRole('alertdialog'));
  fireEvent.click(question.getByRole('button', { name: 'Forget kept answers' }));
  await waitFor(() => expect(sent.map((one) => one.path)).toEqual(['/llm/answers']));
});
