import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { asShare } from './PriceDetails';
import { plainName } from './PriceForm';
import { PricesScreen } from './PricesScreen';
import { exact } from './text';

const money = (micros: number) => ({ amount_micros: String(micros), currency: 'USD' });

/** Made-up prices. */
const price = {
  id: '0193f000-0000-7000-8000-000000000001',
  kind: 'token',
  item: 'sample-model',
  path: 'direct:sample',
  path_kind: 'direct',
  provider: 'sample',
  region: null,
  currency: 'USD',
  starts_on: '2026-12-25',
  read_on: '2026-12-25',
  source_url: 'https://example.com/prices',
  source_note: '',
  built_in: false,
  replaces: null,
  rates: [
    {
      input: money(4_000_000),
      output: money(20_000_000),
      cached_input: money(125_000),
      cache_write: null,
      over_input_tokens: '0',
    },
  ],
  hourly: null,
  summary: '4.00 USD in, 20.00 USD out',
};
const entry = {
  price,
  created_at: '2026-12-25T09:00:00Z',
  withdrawn_at: null,
  withdrawn_because: null,
  needs_check: true,
};

type Answer = [status: number, body: unknown];

/** Play the engine: answer each request by its method and path. */
function playEngine(answers: Record<string, () => Answer>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const name = `${method} ${path.split('?')[0]?.replace('/api/v1/pricing', '')}`;
    const [status, body] = answers[name]?.() ?? [404, { code: 'x', detail: name, next_step: '' }];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request };
  return request;
}

const list = (...items: unknown[]): Answer => [200, { items, next_cursor: null }];

beforeAll(() => {
  // jsdom has no dialogs and no layout
  HTMLDialogElement.prototype.showModal = function show() {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function close() {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('says that an unknown model has an unknown cost, never zero', async () => {
  playEngine({ 'GET /prices': () => list() });
  render(<PricesScreen params={{}} query={new URLSearchParams()} />);
  fireEvent.change(await screen.findByLabelText('Search prices'), { target: { value: 'gpt' } });
  await screen.findByText(/unknown cost, never a cost of zero/);
});

it('asks which price counts when two start on the same day', async () => {
  let sent = 0;
  const request = playEngine({
    'GET /prices': () => list(),
    'GET /same-day': () => [200, { price }],
    'POST /prices': () => {
      sent += 1;
      return sent === 1
        ? [409, { code: 'pricing.price_same_day', detail: 'Clash.', next_step: 'Choose.' }]
        : [201, price];
    },
  });
  render(<PricesScreen params={{}} query={new URLSearchParams()} />);
  await screen.findByText('No prices yet');
  const [add] = screen.getAllByRole('button', { name: 'Add price' });
  if (add) fireEvent.click(add);
  const fill = (label: string, value: string) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  fill('Model', 'sample-model');
  fill('Provider', 'Sample');
  fill('Input, 1M tokens', '3');
  fill('Output, 1M tokens', '15');
  fill('Link to the source', 'https://example.com/prices');
  const save = () => fireEvent.click(screen.getByRole('button', { name: 'Save price' }));
  save();
  await screen.findByText(/There is already a price that starts on/);
  save();
  expect(sent).toBe(1); // nothing is sent before the user has chosen
  fireEvent.click(screen.getByLabelText('Use the new price from this day'));
  fill('Why is the old price wrong?', 'New contract');
  save();
  await waitFor(() => expect(sent).toBe(2));
  const last = request.mock.calls.filter(([it]) => it.method === 'POST').at(-1)?.[0];
  expect(JSON.parse(last?.body ?? '{}')).toMatchObject({
    path: 'direct:sample',
    replace_id: price.id,
    reason: 'New contract',
    rates: [{ input: '3', output: '15', cached_input: null }],
  });
});

it('shows the sum when the shares do not add up to 100%', async () => {
  playEngine({
    'GET /prices': () => list(entry),
    'GET /blended': () => [
      422,
      {
        code: 'pricing.shares_not_100',
        detail: 'The input and output shares add up to 90%, not 100%.',
        next_step: 'Change one of them so that the sum is 100%.',
      },
    ],
  });
  render(<PricesScreen params={{}} query={new URLSearchParams()} />);
  await screen.findByText('Check this price');
  fireEvent.click(screen.getByText('sample-model'));
  await screen.findByText('Nobody compared it with its source for more than 90 days.');
  fireEvent.change(screen.getByLabelText('Output share'), { target: { value: '10' } });
  fireEvent.click(screen.getByRole('button', { name: 'Calculate' }));
  await screen.findByText(/add up to 90%, not 100%/);
});

it('keeps every digit of a rate and of a share', () => {
  expect(exact(money(125_000))).toBe('$0.125');
  expect(exact(money(4_000_000))).toBe('$4.00');
  expect(['80', '5', '100', '33.3', '0', '0.25'].map(asShare)).toEqual([
    '0.80',
    '0.05',
    '1.00',
    '0.333',
    '0.00',
    '0.0025',
  ]);
  expect(plainName(' Amazon  Bedrock ')).toBe('amazon-bedrock');
});

it('opens the price that a cost links to', async () => {
  playEngine({
    'GET /prices': () => list(),
    [`GET /prices/${price.id}`]: () => [
      200,
      { ...entry, withdrawn_at: '2026-12-25T10:00:00Z', withdrawn_because: 'Typing mistake' },
    ],
  });
  render(<PricesScreen params={{}} query={new URLSearchParams({ price: price.id })} />);
  await screen.findByText(/Typing mistake/);
});
