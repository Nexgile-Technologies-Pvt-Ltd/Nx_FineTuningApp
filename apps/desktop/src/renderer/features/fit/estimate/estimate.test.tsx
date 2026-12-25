import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it } from 'vitest';
import type { Bridge } from '../../../../shared/bridge';
import { FitScreen } from '../FitScreen';
import {
  type Inputs,
  type InputsToSend,
  pair,
  type Result,
  shift,
  toInputs,
  toValues,
  validate,
} from './values';

const PROJECT = '0193f000-0000-7000-8000-000000000001';
const LINE = '0193f000-0000-7000-8000-000000000002';
const ESTIMATE = '0193f000-0000-7000-8000-000000000003';
const usd = (micros: number) => ({ amount_micros: String(micros), currency: 'USD' });

/** Made-up numbers. */
const inputs: Inputs = {
  volume: '2000500000',
  volume_low: null,
  volume_high: null,
  volume_note: 'From the token use of 30 days',
  input_share: '0.8000',
  cached_share_of_input: '0.05',
  typical_input_tokens: 2000,
  replaces: { model: 'sample-model', path: 'direct:sample' },
  serving: {
    gpu: 'sample-gpu',
    path: 'own_gpu:sample',
    own_hourly: null,
    at_least: 2,
    hours_per_month: '730',
    other_per_month: null,
    tokens_per_second: null,
    speed_note: '',
    peak_factor: '3',
  },
  training: {
    runs: 3,
    low: usd(12_500_000),
    high: null,
    note: '',
    model_id: null,
    average_tokens: null,
    epochs: '3',
    weight_bits: 16,
    target_id: 'local',
  },
  other_one_time: null,
  months: 12,
  dataset_version_id: null,
  task: 'Sample letters',
};
const result: Result = {
  outcome: 'does_not_pay',
  currency: 'USD',
  headline: 'Tuning would not pay back.',
  detail: '2 GPUs would cost 6,263 USD a month, and today these tokens cost 360 USD.',
  next_step: 'Go on with a model that you can buy.',
  questions: [],
  cases: (['low', 'expected', 'high'] as const).map((name) => ({
    name,
    volume: '2000000000',
    gpus: 2,
    busy_percent: 4.5,
    replaced_per_month: usd(360_000_000),
    serving_per_month: usd(6_263_400_000),
    saving_per_month: usd(-5_903_400_000),
    one_time: usd(37_500_000),
    net: usd(-70_000_000_000),
    payback_months: null,
  })),
  replaced_price: null,
  gpu_price: null,
  training: null,
  break_even: { tokens: '34796666667', gpus: 2, text: '34.8 billion tokens a month, with 2 GPUs' },
  break_even_with_training: null,
  gpu_note: 'Nobody has measured yet whether 2 GPUs can carry the load.',
  peak_tokens_per_second: '2284',
  assumptions: ['All 730 hours a month are paid, also those in which the GPUs are idle.'],
  left_out: ['The time of your staff.'],
  dataset_rows: null,
};

interface Engine {
  saved: boolean;
  overruled: boolean;
  sent: { path: string; body: Record<string, unknown> }[];
}
let engine: Engine;

const estimate = () => ({
  id: ESTIMATE,
  line_id: LINE,
  project_id: PROJECT,
  created_at: '2026-12-25T10:00:00Z',
  inputs,
  result,
  changed_since: ['The price of sample-model changed.'],
});
const price = (kind: string, item: string, path: string, summary: string) => ({
  price: {
    id: item,
    kind,
    item,
    path,
    provider: 'sample',
    summary,
    currency: 'USD',
    starts_on: '',
  },
  withdrawn_at: null,
});

function answer(path: string): unknown {
  if (path === '/api/v1/fit/lines')
    return [
      { id: LINE, name: 'Sample letters', is_archived: false },
      { id: ESTIMATE, name: 'Sample old line', is_archived: true },
    ];
  if (path === '/api/v1/fit/start-check') {
    if (engine.overruled)
      return {
        allowed: true,
        code: 'overruled',
        reason: 'Sample Person has overruled the “no”.',
        next_step: '',
        estimate_id: ESTIMATE,
        notes: [],
      };
    return {
      allowed: false,
      code: engine.saved ? 'no_saving' : 'no_verdict',
      reason: engine.saved ? result.headline : 'Nobody has worked it out yet.',
      next_step: 'Save an estimate.',
      verdict_id: engine.saved ? ESTIMATE : null,
      estimate_id: engine.saved ? ESTIMATE : null,
      notes: [],
    };
  }
  if (path === '/api/v1/fit/verdicts' || path === '/api/v1/fit/alerts') return [];
  if (path === '/api/v1/fit/overrides')
    return engine.overruled
      ? [
          {
            id: ESTIMATE,
            approver: 'Sample Person',
            kind: 'privacy',
            reason: 'It must stay here.',
            created_at: '2026-12-25T10:00:00Z',
            ends_on: '2027-01-24',
            closed_at: null,
            closed_because: null,
            active: true,
          },
        ]
      : [];
  if (path === '/api/v1/fit/estimates/proposal')
    return { inputs, notes: ['“Sample letters” used 2 billion tokens in 30 days.'], tasks: [] };
  if (path === '/api/v1/fit/estimates/preview') return { ...estimate(), id: null };
  if (path === '/api/v1/fit/estimates/rivals')
    return {
      outcome: 'nothing_to_compare',
      headline: 'No tested model passes.',
      action: 'Test the cheaper options first.',
      rivals: [],
      left_out: [],
      notes: [],
    };
  if (path === '/api/v1/fit/estimates')
    return { items: engine.saved ? [estimate()] : [], next_cursor: null };
  if (path === '/api/v1/pricing/prices')
    return {
      items: [
        price('token', 'sample-model', 'direct:sample', '$1 in, $2 out'),
        price('gpu', 'sample-gpu', 'own_gpu:sample', '$4.29 an hour'),
      ],
      next_cursor: null,
    };
  throw new Error(`no answer for ${path}`);
}

beforeAll(() => {
  // jsdom has no layout, so give the tables a height
  for (const [name, size] of [
    ['offsetHeight', 600],
    ['offsetWidth', 1000],
  ] as const)
    Object.defineProperty(HTMLElement.prototype, name, { configurable: true, value: size });
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
  const request: Bridge['request'] = async ({ method, path, body }) => {
    const name = path.split('?')[0] ?? '';
    if (method === 'POST') {
      engine.sent.push({ path: name, body: JSON.parse(body ?? '{}') });
      if (name === '/api/v1/fit/estimates') engine.saved = true;
      if (name === '/api/v1/fit/overrides') engine.overruled = true;
    }
    return { status: 200, contentType: 'application/json', body: JSON.stringify(answer(name)) };
  };
  window.nx = { request, api: {}, files: {} } as unknown as Bridge;
});
afterEach(cleanup);

function open(changes: Partial<Engine> = {}) {
  engine = { saved: false, overruled: false, sent: [], ...changes };
  render(
    <MemoryRouter initialEntries={['/fit?part=cost']}>
      <FitScreen
        params={{}}
        query={new URLSearchParams({ project: PROJECT, line: LINE })}
        projectId={PROJECT}
      />
    </MemoryRouter>,
  );
}
const sentTo = (path: string) => engine.sent.filter((it) => it.path === path);

it('moves the decimal point without rounding', () => {
  expect(shift('26097500000', -6)).toBe('26097.5');
  expect(shift('0.8', 2)).toBe('80');
  expect(shift('80', -2)).toBe('0.8');
  expect(shift('0.000001', 6)).toBe('1');
  expect(shift('5', -2)).toBe('0.05');
  expect(shift('1,250.5', 6)).toBe('1250500000');
  expect(shift('0', 6)).toBe('0');
});

it('sends back exactly the inputs that it was given', () => {
  const same: InputsToSend = toInputs(toValues(inputs), inputs, 'USD');
  expect(same).toEqual({ ...inputs, input_share: '0.8' });
  expect(toValues(inputs).volume).toBe('2000.5');
  expect(toValues(inputs).replaces).toBe(pair('sample-model', 'direct:sample'));
});

it('says which number is wrong', () => {
  const values = toValues(inputs);
  expect(validate(values)).toEqual({});
  expect(validate({ ...values, volume: '' })).toEqual({}); // unknown is allowed
  expect(Object.keys(validate({ ...values, volume: 'many', months: '0', runs: '' }))).toEqual([
    'runs',
    'volume',
    'months',
  ]);
  expect(validate({ ...values, volumeLow: '3000' }).volumeLow).toContain('not above');
  expect(validate({ ...values, high: '2' }).high).toContain('not below');
});

it('shows the result while you type, and says why no run may start', async () => {
  open();
  const refusal = await screen.findByRole('group', { name: /No run may start/ });
  expect(within(refusal).getByText('Nobody has worked it out yet.')).toBeTruthy();
  expect(within(refusal).queryByRole('button', { name: 'Overrule this' })).toBeNull();
  expect(await screen.findByText('Tuning would not pay back.')).toBeTruthy();
  expect(screen.getByText('The time of your staff.')).toBeTruthy();
  expect(screen.getByLabelText('Three cases')).toBeTruthy();
  expect(screen.getByText('No tested model passes.')).toBeTruthy();

  fireEvent.change(screen.getByLabelText(/Expected volume/), { target: { value: '' } });
  await waitFor(() => {
    const last = sentTo('/api/v1/fit/estimates/preview').at(-1)?.body.inputs as InputsToSend;
    expect(last.volume).toBeNull();
  });
  fireEvent.change(screen.getByLabelText(/Expected volume/), { target: { value: 'x' } });
  expect(await screen.findByText(/Correct the marked numbers/)).toBeTruthy();
});

it('saves the estimate, and a named person can overrule it', async () => {
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Save estimate' }));
  expect(await screen.findByText('The saved estimate is out of date')).toBeTruthy();
  expect(sentTo('/api/v1/fit/estimates')).toHaveLength(1);

  fireEvent.click(await screen.findByRole('button', { name: 'Overrule this' }));
  const dialog = screen.getByRole('dialog');
  const send = within(dialog).getByRole('button', { name: 'Overrule the “no”' });
  fireEvent.click(send);
  expect(await within(dialog).findByText('Enter the name of the person.')).toBeTruthy();
  expect(within(dialog).getByText('Write why it is worth it.')).toBeTruthy();
  fireEvent.change(within(dialog).getByLabelText('Who answers for this'), {
    target: { value: 'Sample Person' },
  });
  fireEvent.change(within(dialog).getByLabelText('Main reason'), { target: { value: 'privacy' } });
  fireEvent.change(within(dialog).getByLabelText('Why it is worth it'), {
    target: { value: 'It must stay here.' },
  });
  fireEvent.click(send);
  expect(await screen.findByText(/because somebody overruled/)).toBeTruthy();
  expect(sentTo('/api/v1/fit/overrides')[0]?.body).toMatchObject({
    line_id: LINE,
    approver: 'Sample Person',
    kind: 'privacy',
  });
  expect(await screen.findByRole('button', { name: 'End the override' })).toBeTruthy();
});
