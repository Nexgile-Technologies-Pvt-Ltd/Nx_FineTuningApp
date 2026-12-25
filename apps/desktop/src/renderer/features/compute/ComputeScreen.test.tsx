import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { ComputeScreen } from './ComputeScreen';
import {
  type Comparison,
  errorInWords,
  formatMemory,
  freeOf,
  howItLearned,
  type Pack,
  type Report,
  summarise,
  type Verdict,
} from './words';

// jsdom has no dialogs.
beforeAll(() => {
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

const GIB = 1024 ** 3;

function verdict(values: Partial<Verdict>): Verdict {
  return {
    method: 'chat',
    model_size: '8B',
    parameters: 8e9,
    ability: 'runs',
    reason: 'Sample reason.',
    missing: null,
    alternatives: [],
    needed_bytes: 5 * GIB,
    available_bytes: 22 * GIB,
    ...values,
  };
}

const strong = {
  id: 'GPU-strong',
  vendor: 'nvidia' as const,
  name: 'Sample GPU 24 GB',
  memory_total_bytes: 24 * GIB,
  memory_free_bytes: 6 * GIB,
  shares_system_memory: false,
  driver_version: '999.99',
  compute_capability: '8.9',
  can_train: true,
  can_serve: true,
  problem: null,
  next_step: null,
};
const weak = {
  ...strong,
  id: 'GPU-weak',
  name: 'Sample GPU 4 GB',
  memory_total_bytes: 4 * GIB,
  memory_free_bytes: null,
};

function report(values: Partial<Report> = {}): Report {
  return {
    machine: {
      os: 'windows',
      os_version: 'Sample Windows 11',
      architecture: 'x86_64',
      processor: 'Sample Processor',
      cores: 8,
      memory_total_bytes: 32 * GIB,
      memory_free_bytes: null,
      disk_total_bytes: 500e9,
      disk_free_bytes: 100e9,
      is_virtual: true,
      is_remote_session: false,
      gpus: [strong, weak],
    },
    chosen_gpu_id: 'GPU-strong',
    chosen_by_user: false,
    verdicts: [
      verdict({}),
      verdict({ method: 'qlora_4bit' }),
      verdict({
        method: 'qlora_4bit',
        model_size: '70B',
        parameters: 70e9,
        ability: 'does_not_run',
        reason: 'It needs about 46 GB, and 6 GB are free.',
        missing: '40 GB of GPU memory',
        alternatives: ['Choose a smaller model: 8B works here.', 'Send the run to a GPU server.'],
      }),
    ],
    notes: [],
    changes: [],
    checked_at: '2026-12-25T09:00:00Z',
    duration_ms: 5,
    ...values,
  };
}

const pack: Pack = {
  kind: 'trainer',
  name: 'Training on NVIDIA GPUs',
  state: 'not_installed',
  installed_versions: [],
  newest_version: '2026.12.1',
  download_bytes: 3.2e9,
  installed_bytes: 6.1e9,
  versions: [],
  hosts: ['files.example.com'],
  licences: ['MIT'],
  progress: null,
  job_id: null,
  reason: null,
  next_step: null,
};

type Answer = [status: number, body: unknown];

/** Play the engine: answer each request with what `answers` returns for its method and path. */
function playEngine(answers: Record<string, (body: unknown) => Answer>, more: object = {}) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const answer = answers[`${method} ${path.replace('/api/v1/compute', '')}`];
    const [status, result] = answer?.(body ? JSON.parse(body) : null) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(result) };
  });
  window.nx = { request, ...more } as unknown as NonNullable<typeof window.nx>;
  return request;
}

const open = (query = '') => render(<ComputeScreen query={new URLSearchParams(query)} />);

it('says what runs, and shows free and total memory with "unknown" for missing values', async () => {
  playEngine({ 'GET /probe': () => [200, report()] });
  open();
  await screen.findByText('This computer can train models up to 8B.');
  expect(screen.getAllByText('6 GB free of 24 GB').length).toBeGreaterThan(0);
  expect(screen.getAllByText('unknown free of 4 GB').length).toBeGreaterThan(0);
  expect(screen.getByText('unknown free of 32 GB')).toBeTruthy();
  expect(screen.getByText('Sample Windows 11 (virtual machine)')).toBeTruthy();
});

it('names what is missing and what to do instead', async () => {
  playEngine({ 'GET /probe': () => [200, report()] });
  open();
  fireEvent.click(
    await screen.findByRole('button', {
      name: 'Train with QLoRA, 4 bits, 70B: Does not run. Show why',
    }),
  );
  const panel = await screen.findByRole('dialog');
  expect(within(panel).getByText('40 GB of GPU memory')).toBeTruthy();
  expect(within(panel).getByText('Send the run to a GPU server.')).toBeTruthy();
});

it('checks again and shows what has changed', async () => {
  playEngine({
    'GET /probe': () => [200, report()],
    'POST /probe': () => [
      200,
      report({
        machine: { ...report().machine, gpus: [] },
        chosen_gpu_id: null,
        verdicts: [verdict({})],
        changes: ['Sample GPU 24 GB is no longer there.'],
      }),
    ],
  });
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Check again' }));
  await screen.findByText('Sample GPU 24 GB is no longer there.');
  expect(screen.getByText('Training needs another computer.')).toBeTruthy();
});

it('lets the user choose the other GPU', async () => {
  const request = playEngine({
    'GET /probe': () => [200, report()],
    'PUT /probe/gpu': (body) => {
      const { gpu_id } = body as { gpu_id: string };
      return [200, report({ chosen_gpu_id: gpu_id, chosen_by_user: true })];
    },
  });
  open();
  fireEvent.click(await screen.findByRole('radio', { name: 'Sample GPU 4 GB' }));
  await screen.findByText('You chose it.');
  expect(request).toHaveBeenLastCalledWith(
    expect.objectContaining({ method: 'PUT', body: JSON.stringify({ gpu_id: 'GPU-weak' }) }),
  );
});

it('shows the reason and the next step when a check fails', async () => {
  playEngine({
    'GET /probe': () => [
      503,
      {
        title: 'Not available',
        status: 503,
        code: 'core.workspace_not_open',
        detail: 'No workspace is open.',
        next_step: 'Open one.',
      },
    ],
  });
  open();
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('No workspace is open.');
  expect(alert.textContent).toContain('Open one.');
});

it('asks before it loads a pack, and names the addresses', async () => {
  let state: Pack = pack;
  const request = playEngine({
    'GET /packs': () => [200, { items: [state] }],
    'POST /packs/trainer/install': () => {
      state = {
        ...pack,
        state: 'installing',
        progress: { step: 'Downloading', done_bytes: 1e9, total_bytes: 3.2e9 },
      };
      return [202, state];
    },
  });
  open('tab=packs');
  fireEvent.click(await screen.findByRole('button', { name: 'Install' }));
  const question = await screen.findByRole('alertdialog');
  expect(within(question).getByText('files.example.com')).toBeTruthy();
  expect(within(question).getByText('3.2 GB')).toBeTruthy();
  expect(request).toHaveBeenCalledTimes(1);
  fireEvent.click(within(question).getByRole('button', { name: 'Allow and install' }));
  await screen.findByText('1 GB of 3.2 GB');
  expect(screen.getByRole('button', { name: 'Cancel the installation' })).toBeTruthy();
});

it('offers a repair for a damaged pack, and blocks removing one in use', async () => {
  playEngine({
    'GET /packs': () => [
      200,
      {
        items: [
          {
            ...pack,
            state: 'damaged',
            reason: '1 files of version 1.0.0 are missing or changed.',
            next_step: 'Choose Repair.',
            versions: [{ version: '1.0.0', bytes: 6e9, damaged_files: 1, used_by: ['Claims'] }],
          },
        ],
      },
    ],
  });
  open('tab=packs');
  await screen.findByRole('button', { name: 'Repair version 1.0.0' });
  const remove = screen.getByRole('button', { name: 'Remove version 1.0.0' });
  expect(remove.getAttribute('aria-disabled')).toBe('true');
  expect(screen.getByText(/These runs still need it: Claims/)).toBeTruthy();
});

it('keeps the file name when the engine refuses the file', async () => {
  playEngine({
    'GET /packs': () => [200, { items: [pack] }],
    'POST /packs/trainer/install-from-file': () => [
      400,
      {
        title: 'x',
        status: 400,
        code: 'compute.pack_failed',
        detail: 'The file “a.nxpack” cannot be found.',
        next_step: 'Choose another file.',
      },
    ],
  });
  open('tab=packs');
  fireEvent.click(await screen.findByRole('button', { name: 'Install from a file' }));
  const dialog = await screen.findByRole('dialog');
  const field = within(dialog).getByLabelText('File') as HTMLInputElement;
  fireEvent.click(within(dialog).getByRole('button', { name: 'Install from this file' }));
  await within(dialog).findByText('Enter the folder and the name of the file.');
  fireEvent.change(field, { target: { value: '/tmp/a.nxpack' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Install from this file' }));
  await waitFor(() => expect(dialog.textContent).toContain('cannot be found'));
  expect(field.value).toBe('/tmp/a.nxpack');
});

it('installs a chosen file, and saves a pack into a chosen folder, without knowing the path', async () => {
  const release = vi.fn(async () => undefined);
  const choose = vi.fn(async ({ kind }: { kind: 'file' | 'folder' }) =>
    kind === 'file'
      ? [{ id: 'handle-1', name: 'training.nxpack', kind }]
      : [{ id: 'handle-2', name: 'USB', kind }],
  );
  const asked = vi.fn<(body: unknown) => Answer>(() => [202, pack]);
  playEngine(
    {
      'GET /packs': () => [200, { items: [pack] }],
      'POST /packs/trainer/install-from-file': asked,
      'POST /packs/trainer/save-to-file': asked,
    },
    { files: { choose, release } },
  );
  open('tab=packs');
  const ask = async (question: string, button: string) => {
    fireEvent.click(await screen.findByRole('button', { name: question }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: button }));
    const field = within(dialog).getByLabelText('File') as HTMLInputElement;
    await waitFor(() => expect(field.value).not.toBe(''));
    return { dialog, field };
  };

  const file = await ask('Install from a file', 'Choose the file');
  expect(file.field.value).toBe('training.nxpack');
  fireEvent.click(within(file.dialog).getByRole('button', { name: 'Install from this file' }));
  await waitFor(() => expect(asked).toHaveBeenLastCalledWith({ path: { $handle: 'handle-1' } }));
  await waitFor(() => expect(release).toHaveBeenLastCalledWith(['handle-1']));

  const folder = await ask('Save as a file', 'Choose the folder');
  expect(folder.field.value).toBe('Training on NVIDIA GPUs 2026.12.1.nxpack');
  expect(folder.dialog.textContent).toContain('In the folder USB.');
  fireEvent.change(folder.field, { target: { value: `${'x'.repeat(60)}.nxpack` } });
  fireEvent.click(within(folder.dialog).getByRole('button', { name: 'Load and save' }));
  await within(folder.dialog).findByText('Use a name of at most 60 letters.');
  fireEvent.change(folder.field, { target: { value: 'training.nxpack' } });
  fireEvent.click(within(folder.dialog).getByRole('button', { name: 'Load and save' }));
  await waitFor(() =>
    expect(asked).toHaveBeenLastCalledWith({
      path: { $handle: 'handle-2', child: 'training.nxpack' },
    }),
  );
});

it('takes a typed place instead of the chosen file', async () => {
  const asked = vi.fn<(body: unknown) => Answer>(() => [202, pack]);
  playEngine(
    {
      'GET /packs': () => [200, { items: [pack] }],
      'POST /packs/trainer/install-from-file': asked,
    },
    {
      files: {
        choose: async () => [{ id: 'handle-1', name: 'a.nxpack', kind: 'file' }],
        release: async () => undefined,
      },
    },
  );
  open('tab=packs');
  fireEvent.click(await screen.findByRole('button', { name: 'Install from a file' }));
  const dialog = await screen.findByRole('dialog');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Choose the file' }));
  const field = within(dialog).getByLabelText('File') as HTMLInputElement;
  await waitFor(() => expect(field.value).toBe('a.nxpack'));
  fireEvent.change(field, { target: { value: '/tmp/b.nxpack' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Install from this file' }));
  await waitFor(() => expect(asked).toHaveBeenLastCalledWith({ path: '/tmp/b.nxpack' }));
});

it('writes memory in the units that memory is sold in', () => {
  expect(formatMemory(24 * GIB)).toBe('24 GB');
  expect(formatMemory(null)).toBe('unknown');
  expect(freeOf(null, null)).toBe('unknown');
  expect(freeOf(0, 8 * GIB)).toBe('0 GB free of 8 GB');
});

it('does not call an unknown value a "no"', () => {
  const unknown = report({ verdicts: [verdict({ method: 'lora', ability: 'unknown' })] });
  expect(summarise(unknown).title).toBe('The app could not find out what this computer can train.');
});

const comparison: Comparison = {
  run_id: 'run-1',
  created_at: '2026-12-25T09:00:00Z',
  device: 'Sample GPU 24 GB',
  model_id: 'sample-8b',
  method: 'qlora_4bit',
  weight_bits: 4,
  parts: [
    {
      name: 'weights',
      label: 'Model weights',
      formula: 'sample formula for the weights',
      estimated_bytes: 6 * GIB,
      measured_bytes: 5 * GIB,
    },
    {
      name: 'overhead',
      label: 'Driver and spare space',
      formula: 'sample formula for the rest',
      estimated_bytes: 3 * GIB,
      measured_bytes: null,
    },
  ],
  estimated_bytes: 9 * GIB,
  measured_bytes: 10 * GIB,
  error: -0.1,
  low_seconds: 600,
  high_seconds: 1200,
  measured_seconds: 900,
  tokens_per_second: 1234.5,
};

it('shows each estimate beside its measurement, and the parts with their formulas', async () => {
  const waiting: Comparison = {
    ...comparison,
    run_id: 'run-2',
    model_id: 'sample-4b',
    method: 'kto+full',
    weight_bits: 16,
    measured_bytes: null,
    error: null,
    low_seconds: null,
    high_seconds: null,
    measured_seconds: null,
    tokens_per_second: null,
  };
  playEngine({ 'GET /estimates': () => [200, { items: [comparison, waiting] }] });
  open('tab=estimates');
  const table = await screen.findByRole('grid', { name: /Runs with their estimate/ });
  const [first, second] = within(table).getAllByRole('row').slice(1);
  expect(first?.textContent).toContain('9 GB');
  expect(first?.textContent).toContain('10 GB');
  expect(first?.textContent).toContain('10 % too low');
  expect(first?.textContent).toContain('10 min to 20 min');
  expect(second?.textContent).toContain('not measured');
  expect(second?.textContent).toContain('sample-4b, KTO with all weights, 16 bits');
  expect(screen.getByText(/1 run was measured. The largest error is: 10 % too low/)).toBeTruthy();
  fireEvent.click(first as HTMLElement);
  const dialog = await screen.findByRole('dialog');
  expect(within(dialog).getByText('sample formula for the weights')).toBeTruthy();
  expect(within(dialog).getByText('no value')).toBeTruthy();
  expect(within(dialog).getByText('1,235 tokens per second')).toBeTruthy();
});

it('says what to do while there is no estimate', async () => {
  playEngine({ 'GET /estimates': () => [200, { items: [] }] });
  open('tab=estimates');
  expect(await screen.findByText('No run was estimated yet')).toBeTruthy();
});

it('says how a run learned', () => {
  expect(howItLearned('lora')).toBe('LoRA');
  expect(howItLearned('qlora_4bit')).toBe('LoRA');
  expect(howItLearned('qlora_4bit+dora')).toBe('DoRA');
  expect(howItLearned('lora+full')).toBe('all weights');
  expect(howItLearned('orpo')).toBe('ORPO with LoRA');
  expect(howItLearned('grpo+dora')).toBe('GRPO with DoRA');
  expect(howItLearned('distil_on_policy')).toBe('a teacher that scores answers, with LoRA');
});

it('writes an error in words', () => {
  expect(errorInWords(0.254)).toBe('25 % too high');
  expect(errorInWords(-0.031)).toBe('3 % too low');
  expect(errorInWords(0.001)).toBe('less than 1 %');
  expect(errorInWords(null)).toBe('not measured');
});
