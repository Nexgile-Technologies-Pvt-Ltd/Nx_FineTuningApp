import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { PricesScreen } from './PricesScreen';
import type { Comparison, OwnGpuPrice, OwnGpus, Path } from './prices';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

type Answer = [status: number, body: unknown];

/** Play the engine. The key is the method and the path without its query. */
function playEngine(answers: Record<string, (query: URLSearchParams) => Answer>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    // A real engine takes a moment, and the screen draws itself meanwhile.
    await new Promise((resolve) => setTimeout(resolve, 5));
    const url = new URL(path, 'http://engine');
    const [status, value] = answers[`${method} ${url.pathname.replace('/api/v1', '')}`]?.(
      url.searchParams,
    ) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}

const lastAsked = (request: ReturnType<typeof playEngine>) =>
  request.mock.calls
    .map(([call]) => new URL(call.path, 'http://engine'))
    .filter((url) => url.pathname === '/api/v1/router/prices')
    .at(-1)
    ?.searchParams.toString();

function open() {
  render(
    <MemoryRouter>
      <PricesScreen params={{}} query={new URLSearchParams('project=p1')} />
    </MemoryRouter>,
  );
}

const button = (name: string | RegExp) => screen.findByRole('button', { name });
const press = async (name: string | RegExp) => fireEvent.click(await button(name));
const write = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const row = async (name: RegExp) => within(await screen.findByRole('row', { name }));

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name, price and number in this file is made up.
const usd = (dollars: number) => ({
  amount_micros: String(Math.round(dollars * 1_000_000)),
  currency: 'USD',
});

function path(name: string, more: Partial<Path> = {}): Path {
  return {
    name,
    model_id: 'sample-model',
    kind: 'open',
    path: 'direct:sample-provider',
    path_kind: 'direct',
    provider: 'sample-provider',
    region: 'us',
    target_id: name,
    rates: { input: usd(1), output: usd(4), cached_input: usd(0.125), over_input_tokens: 0 },
    own_gpu: null,
    is_free: false,
    price_id: 'price-1',
    starts_on: '2026-12-01',
    needs_check: false,
    per_million: usd(1.6),
    cost: usd(4),
    problem: null,
    next_step: null,
    not_allowed: null,
    is_cheapest: false,
    ...more,
  };
}
function ownGpu(more: Partial<OwnGpuPrice> = {}): OwnGpuPrice {
  return {
    plan: { gpu: 'Sample GPU', gpu_count: 2, hours_per_day: 24, tokens_per_day: 1_000_000 },
    hourly: usd(2),
    price_id: 'price-2',
    starts_on: '2026-12-01',
    per_million: usd(48),
    problem: null,
    next_step: null,
    is_measured: true,
    paid_hours: 168,
    tokens: 14_000_000,
    days: 7,
    use_percent: 5,
    tokens_per_second: 463,
    per_million_at_full_use: usd(2.4),
    ...more,
  };
}
function compared(paths: Path[], more: Partial<Comparison> = {}): Comparison {
  return {
    task: null,
    tasks: ['Claims triage', 'Letters'],
    on: '2026-12-25',
    size: {
      input_tokens: 2_000,
      cached_input_tokens: 0,
      output_tokens: 500,
      source: 'example',
      requests: 0,
    },
    paths,
    currencies: ['USD'],
    ...more,
  };
}
const thisComputer: OwnGpus = { id: 'local', name: null, path: 'own_gpu:local', price: null };
const centre: OwnGpus = {
  id: 't9',
  name: 'Sample: Centre',
  path: 'own_gpu:sample-centre',
  price: null,
};
function engineWith(comparison: Comparison, gpus: OwnGpus[] = [thisComputer]) {
  return {
    'GET /router/prices': (): Answer => [200, comparison],
    'GET /router/own-gpus': (): Answer => [200, gpus],
  };
}

it('shows the ways to an answer side by side, and says which one has the lowest price', async () => {
  playEngine(
    engineWith(
      compared([
        path('Sample: Cheap but not tested', {
          cost: usd(1),
          not_allowed: 'It has not passed the tests for this task.',
        }),
        path('Sample: Direct', { is_cheapest: true }),
        path('sample-model', {
          path: 'cloud_region:sample-cloud:eu-1',
          path_kind: 'cloud_region',
          provider: 'sample-cloud',
          region: 'eu-1',
          target_id: null,
          cost: usd(4.4),
        }),
      ]),
    ),
  );
  open();

  const direct = await row(/Sample: Direct/);
  expect(direct.getByText('Lowest price')).toBeDefined();
  expect(direct.getByText('$1.00 in, $0.125 cached, $4.00 out')).toBeDefined();
  expect(direct.getByText('Counts from Dec 1, 2026')).toBeDefined();
  expect(direct.getByText('$4.00')).toBeDefined();
  const untested = await row(/not tested/);
  expect(untested.getByText('It has not passed the tests for this task.')).toBeDefined();
  expect(untested.queryByText('Lowest price')).toBeNull();
  const unused = await row(/Cloud region, sample-cloud/);
  expect(unused.getByText('No service yet')).toBeDefined();
  expect(unused.getByRole('link', { name: 'Add the model' })).toBeDefined();
  expect(screen.getByText(/An example, because no request was counted yet/)).toBeDefined();
});

it('says that a way without a price is never taken because of its price', async () => {
  playEngine(
    engineWith(
      compared([
        path('Sample: No price', {
          rates: null,
          per_million: null,
          cost: null,
          problem: 'Nobody entered how this model is paid.',
          next_step: 'Change the model, and enter its way of buying.',
        }),
      ]),
    ),
  );
  open();

  const missing = await row(/Sample: No price/);
  expect(missing.getByText('No price')).toBeDefined();
  expect(missing.getByText(/the router never takes it because of its price/)).toBeDefined();
  expect(screen.queryByText('Lowest price')).toBeNull();
});

it('explains the high price of own GPUs that are nearly idle', async () => {
  const price = ownGpu();
  playEngine(
    engineWith(
      compared([
        path('Sample: Centre', { path: centre.path, path_kind: 'own_gpu', own_gpu: price }),
      ]),
      [thisComputer, { ...centre, price }],
    ),
  );
  open();

  const [ways, gpus] = await waitFor(() => {
    const rows = screen.getAllByRole('row', { name: /Sample: Centre/ });
    expect(rows).toHaveLength(2);
    return rows;
  });
  for (const found of [ways, gpus]) {
    const words = found?.textContent;
    expect(words).toContain('2 GPUs, 168 paid hours and 14,000,000 tokens');
    expect(words).toContain('Nearly idle: worked 5% of the paid hours');
    expect(words).toContain('idle hours cost the same. At full use, 1M tokens would cost $2.40.');
  }
  expect(gpus?.textContent).toContain('$48.00');
});

it('compares for one task, one day and one size of a request', async () => {
  const request = playEngine(engineWith(compared([path('Sample: Direct')], { task: 'Letters' })));
  open();
  await row(/Sample: Direct/);
  expect(lastAsked(request)).toBe('');

  write('Task', 'Letters');
  await waitFor(() => expect(lastAsked(request)).toBe('task=Letters'));
  write('Prices of this day', '2027-01-15');
  await waitFor(() => expect(lastAsked(request)).toBe('task=Letters&on=2027-01-15'));
  await waitFor(() =>
    expect(screen.getByLabelText<HTMLInputElement>('Tokens in a request').value).toBe('2000'),
  );
  write('Tokens in a request', '5,000');
  await waitFor(() => expect(lastAsked(request)).toContain('input_tokens=5000'));
  expect(lastAsked(request)).toContain('output_tokens=500');

  const calls = request.mock.calls.length;
  write('Of these, cached', '6000');
  expect(await screen.findByText('The cached tokens are a part of the request.')).toBeDefined();
  write('Of these, cached', 'many');
  expect(await screen.findByText('Enter whole numbers of tokens, 0 or more.')).toBeDefined();
  expect(
    request.mock.calls.slice(calls).every(([call]) => !call.path.includes('cached_input')),
  ).toBe(true);

  await press('Use the usual size');
  await waitFor(() => expect(lastAsked(request)).toBe('task=Letters&on=2027-01-15'));
});

it('does not name a lowest price between two currencies', async () => {
  playEngine(
    engineWith(
      compared(
        [
          path('Sample: Direct'),
          path('Sample: Other', { cost: { amount_micros: '3000000', currency: 'EUR' } }),
        ],
        { currencies: ['EUR', 'USD'] },
      ),
    ),
  );
  open();

  expect(await screen.findByText('These prices are in EUR and USD.')).toBeDefined();
  expect(screen.getByText('€3.00')).toBeDefined();
  expect(screen.queryByText('Lowest price')).toBeNull();
});

it('takes the paid hours of a GPU from the price book, and compares again', async () => {
  let saved: OwnGpus = centre;
  const prices = [
    { price: { kind: 'gpu', path: 'own_gpu:sample-centre', item: 'Sample GPU' } },
    { price: { kind: 'gpu', path: 'own_gpu:other', item: 'Sample: Other GPU' } },
    { price: { kind: 'tokens', path: 'own_gpu:sample-centre', item: 'sample-model' } },
  ];
  const request = playEngine({
    'GET /router/prices': () => [200, compared([path('Sample: Direct')])],
    'GET /router/own-gpus': () => [200, [thisComputer, saved]],
    'GET /pricing/prices': () => [200, { items: prices, next_cursor: null }],
    'PUT /router/own-gpus/t9': () => {
      saved = { ...centre, price: ownGpu({ is_measured: false, days: 0, use_percent: null }) };
      return [200, saved];
    },
    'DELETE /router/own-gpus/t9': () => {
      saved = centre;
      return [204, null];
    },
  });
  open();

  fireEvent.click((await row(/Sample: Centre/)).getByRole('button', { name: 'Enter the hours' }));
  const gpu = await screen.findByLabelText<HTMLSelectElement>('GPU');
  expect([...gpu.options].map((option) => option.value)).toEqual(['Sample GPU']);
  await press('Save');
  expect(await screen.findByText('Enter how many tokens you expect, 1 or more.')).toBeDefined();
  write('Number of GPUs', '2');
  write('Paid hours a day', '25');
  write('Tokens that you expect a day', '1,000,000');
  await press('Save');
  expect(await screen.findByText('Enter a number from 1 to 24.')).toBeDefined();
  expect(request.mock.calls.some(([call]) => call.method === 'PUT')).toBe(false);
  const compares = () =>
    request.mock.calls.filter(([call]) => call.path.startsWith('/api/v1/router/prices')).length;
  const before = compares();
  write('Paid hours a day', '24');
  await press('Save');

  expect((await row(/as you expect/)).getByText('2 × Sample GPU, $2.00 an hour')).toBeDefined();
  const put = request.mock.calls.find(([call]) => call.method === 'PUT')?.[0];
  expect(JSON.parse(put?.body ?? 'null')).toEqual({
    gpu: 'Sample GPU',
    gpu_count: 2,
    hours_per_day: 24,
    tokens_per_day: 1_000_000,
  });
  expect(compares()).toBeGreaterThan(before);

  await press('Remove');
  expect(await screen.findByText(/a rule for the cheapest model takes it last/)).toBeDefined();
  await press('Forget them');
  await waitFor(() => expect(screen.queryByText(/as you expect/)).toBeNull());
});

it('says what to do when the price book does not have the GPU', async () => {
  playEngine({
    ...engineWith(compared([path('Sample: Direct')])),
    'GET /pricing/prices': () => [200, { items: [], next_cursor: null }],
  });
  open();

  await press('Enter the hours');
  expect(await screen.findByText('The price book has no price for these GPUs yet.')).toBeDefined();
  expect(screen.getByRole('link', { name: 'Open the price book' })).toBeDefined();
});

it('says so while it loads, when there is no model, and when the engine cannot answer', async () => {
  playEngine(engineWith(compared([])));
  open();
  expect(screen.getByText('Loading the prices')).toBeDefined();
  expect(await screen.findByText('No model yet')).toBeDefined();
  cleanup();

  playEngine({
    ...engineWith(compared([])),
    'GET /router/prices': () => [
      400,
      { code: 'router.unknown_task', detail: 'No rule names this task.', next_step: 'Choose one.' },
    ],
  });
  open();
  expect(await screen.findByText(/No rule names this task\./)).toBeDefined();
});
