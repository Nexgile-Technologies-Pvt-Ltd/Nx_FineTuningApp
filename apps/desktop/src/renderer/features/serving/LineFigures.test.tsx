import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { LineFigures, rate, seconds } from './LineFigures';

type Version = Schemas['VersionFigures'];

const version: Version = {
  version_id: 'version-2',
  name: 'v2',
  is_live: true,
  requests: 1240,
  errors: 12,
  cancelled: 31,
  refused: 0,
  first_token: { p50_ms: 210, p95_ms: 890, requests: 1100 },
  total: { p50_ms: 1200, p95_ms: 12_400, requests: 1197 },
  requests_per_minute: 0.861,
  output_tokens_per_second: 35.61,
  gpu_use_percent: 42.4,
  agents: [
    { agent_id: 'a', name: 'Sample desk', requests: 1200, errors: 12, cancelled: 1 },
    { agent_id: null, name: 'Unknown agent', requests: 40, errors: 0, cancelled: 30 },
  ],
};
const quiet: Version = {
  version_id: 'version-1',
  name: 'v1',
  is_live: false,
  requests: 0,
  errors: 0,
  cancelled: 0,
  refused: 0,
  requests_per_minute: 0,
  agents: [],
};

const abroad: Schemas['CopyFigures'] = {
  ...version,
  copy_id: 'copy-1',
  place_name: 'Our cluster',
  region: 'own-data-centre',
  is_live: false,
  total: { p50_ms: 3100, p95_ms: 4200, requests: 1197 },
  gpu_use_percent: null,
  agents: [{ agent_id: 'a', name: 'Sample desk', requests: 77, errors: 0, cancelled: 0 }],
};

let versions: Version[];
let copies: Schemas['CopyFigures'][];
let asked: URLSearchParams[];

beforeEach(() => {
  asked = [];
  copies = [];
  window.nx = {
    request: async ({ path }: { path: string }) => {
      const query = new URLSearchParams(path.split('?')[1]);
      asked.push(query);
      const body = {
        line_id: 'line',
        since: query.get('since'),
        until: query.get('until'),
        kept_days: 90,
        versions,
        copies,
      };
      return { status: 200, contentType: 'application/json', body: JSON.stringify(body) };
    },
  } as unknown as NonNullable<typeof window.nx>;
});
afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const table = (name: string) => within(screen.getByRole('grid', { name }));

it('shows each figure with the number of requests behind it, and the period', async () => {
  versions = [version];
  render(<LineFigures lineId="line" />);
  await screen.findByText('p95 0.89 s');
  const speed = table('Speed and errors of each version');
  expect(speed.getByText('of 1,100 answers')).toBeTruthy();
  expect(speed.getByText('p95 12.4 s')).toBeTruthy();
  expect(speed.getByText('0.86 a minute')).toBeTruthy();
  expect(speed.getByText('35.61')).toBeTruthy();
  expect(speed.getByText('42.4%')).toBeTruthy();
  // Cancelled requests are apart from errors.
  expect(speed.getByText('12')).toBeTruthy();
  expect(speed.getByText('31')).toBeTruthy();
  expect(speed.getByText('2.5%')).toBeTruthy();
  expect(screen.getByText(/^From .* to .*\.$/)).toBeTruthy();
  expect(table('Agents that called').getByText('Sample desk')).toBeTruthy();
  expect(screen.queryByText(/fewer than 20 answers/)).toBeNull();
});

it('shows a copy at another place in a row of its own', async () => {
  versions = [version];
  copies = [abroad];
  render(<LineFigures lineId="line" />);
  await screen.findByText('p95 4.2 s');
  const speed = table('Speed and errors of each version');
  expect(speed.getAllByText('v2')).toHaveLength(2);
  expect(speed.getAllByText('Live')).toHaveLength(1);
  expect(speed.getByText('At “Our cluster”, own-data-centre')).toBeTruthy();
  expect(speed.getByText('p95 12.4 s')).toBeTruthy();
  expect(speed.getByText('not available')).toBeTruthy();
  const agents = table('Agents that called');
  expect(agents.getByText('77')).toBeTruthy();
  expect(agents.getByText('At “Our cluster”, own-data-centre')).toBeTruthy();
});

it('says "no requests" and "not available", never zero', async () => {
  versions = [quiet];
  render(<LineFigures lineId="line" />);
  await waitFor(() => expect(screen.getAllByText('no requests').length).toBe(3));
  expect(screen.getByText('not available')).toBeTruthy();
  expect(screen.queryByText(/0 s/)).toBeNull();
  expect(screen.queryByRole('grid', { name: 'Agents that called' })).toBeNull();
});

it('shows apart what the guardrails added, and only when there are any', async () => {
  versions = [version, quiet];
  render(<LineFigures lineId="line" />);
  await screen.findByText('p95 0.89 s');
  expect(screen.queryByText('Of it guardrails')).toBeNull();
  cleanup();
  const checked = {
    ...version,
    guardrails_first: { p50_ms: 3, p95_ms: 14, requests: 1100 },
    guardrails_total: { p50_ms: 0.4, p95_ms: 0.8, requests: 1190 },
    refused: 62,
  };
  versions = [checked, quiet];
  render(<LineFigures lineId="line" />);
  await screen.findByText('Of it guardrails');
  screen.getByText('First word: p95 14 ms');
  screen.getByText('Whole: p95 under 1 ms');
  screen.getByText('of 1,190 answers');
  screen.getByText('Refused');
  screen.getByText('62');
});

it('warns when one slow request decides p95', async () => {
  versions = [
    {
      ...version,
      requests: 1,
      errors: 0,
      cancelled: 0,
      first_token: null,
      total: { p50_ms: 9000, p95_ms: 9000, requests: 1 },
    },
  ];
  render(<LineFigures lineId="line" />);
  await screen.findByText('of 1 answer');
  expect(screen.getByText('not measured')).toBeTruthy();
  expect(
    screen.getByText(/With fewer than 20 answers, p95 is simply the slowest one/),
  ).toBeTruthy();
});

it('asks for the period that the user chose', async () => {
  versions = [];
  render(<LineFigures lineId="line" />);
  await screen.findByText('No requests in this period');
  fireEvent.change(screen.getByLabelText('Period'), { target: { value: '1' } });
  await waitFor(() => expect(asked).toHaveLength(2));
  const hours = asked.map((query) => {
    const [since, until] = ['since', 'until'].map((name) => Date.parse(query.get(name) ?? ''));
    return ((until ?? 0) - (since ?? 0)) / 3_600_000;
  });
  expect(hours).toEqual([24, 1]);
});

it('writes small and large values so that they can be read', () => {
  expect([seconds(4), seconds(230), seconds(12_430)]).toEqual(['4 ms', '0.23 s', '12.4 s']);
  expect([rate(0.0132), rate(7.46), rate(1234.4)]).toEqual(['0.013', '7.5', '1,234']);
});
