/** The chart of the break-even volumes, as the picture that a user saves (#65). */
import { ChartServicesProvider } from '@nexgile/ui/charts';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { BreakEven, breakEvenChart, type Rivals } from './BreakEven';

type Rival = Rivals['rivals'][number];

const rival = (
  name: string,
  price: number,
  tokens: string | null,
  changes: Partial<Rival> = {},
): Rival => ({
  model_id: name.toLowerCase().replaceAll(' ', '-'),
  name,
  tested: '190 of 200 cases',
  price: {
    amount: { amount_micros: String(price * 1_000_000), currency: 'USD' },
    text: 'The sample rate',
    source_url: 'https://example.com/prices',
    read_on: '2026-12-20',
    notes: ['The batch rate is used.'],
  } as Rival['price'],
  break_even: {
    tokens,
    gpus: tokens === null ? null : 2,
    text: tokens === null ? 'Never. It costs less than own GPUs at every volume.' : `${tokens}`,
  } as Rival['break_even'],
  more_gpus: false,
  ...changes,
});

/** The four values of docs/requirements.md. The results of the test are made up. */
const FOUR = [
  rival('Claude Haiku 5.5', 0.18, '34796666667'),
  rival('gpt-oss-120B', 0.24, '26097500000'),
  rival('Claude Sonnet 5.6', 3.6, '1739833334'),
  rival('Claude Opus 5.6', 7.2, '869916667'),
];

const found = (changes: Partial<Rivals> = {}): Rivals => ({
  outcome: 'below',
  headline: 'Claude Haiku 5.5 is the hardest to beat',
  action: 'Do not tune to save money',
  test_set: '“Sample cases”, version 2',
  cases: 200,
  currency: 'USD',
  gpu: null,
  gpus: 2,
  rivals: FOUR,
  left_out: [],
  question: null,
  notes: ['The cost of training is left out.'],
  current_volume: '2000000000',
  current_note: '',
  planned_volume: '30000000000',
  ...changes,
});

beforeAll(() => {
  // jsdom has no layout, so give the tables a height, and the chart nothing to watch
  for (const [name, size] of [
    ['offsetHeight', 600],
    ['offsetWidth', 1000],
  ] as const)
    Object.defineProperty(HTMLElement.prototype, name, { configurable: true, value: size });
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});
afterEach(cleanup);

async function picture(data: Rivals): Promise<string[]> {
  const saveFile = vi.fn(async (_name: string, _content: Blob) => true);
  render(
    <ChartServicesProvider services={{ saveFile }}>
      <BreakEven rivals={data} />
    </ChartServicesProvider>,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Export' }));
  fireEvent.click(await screen.findByRole('menuitem', { name: 'Picture that scales (SVG)' }));
  await waitFor(() => expect(saveFile).toHaveBeenCalled());
  const content = saveFile.mock.calls[0]?.[1] as Blob;
  const svg = await new Promise<string>((done) => {
    const reader = new FileReader();
    reader.onload = () => done(String(reader.result));
    reader.readAsText(content);
  });
  const parsed = new DOMParser().parseFromString(svg, 'image/svg+xml');
  return [...parsed.querySelectorAll('text')].map((it) => it.textContent ?? '');
}

it('draws the four values of the requirement, and both volumes', async () => {
  const words = (await picture(found())).join('\n');
  for (const value of ['0.9B', '1.7B', '26.1B', '34.8B', 'Now, 2B', 'Planned, 30B'])
    expect(words).toContain(value);
  expect(words).toContain('Claude Haiku 5.5 is the hardest to beat');
  expect(screen.getByText('The cost of training is left out.')).toBeTruthy();
});

it('marks what the plan reaches in words too', () => {
  const [series] = breakEvenChart.plot(found()).series;
  expect(series?.marks.map((it) => [it.tone, it.note])).toEqual([
    [undefined, 'above the plan'],
    ['good', 'the plan reaches it'],
    ['good', 'the plan reaches it'],
    ['good', 'the plan reaches it'],
  ]);
  const [unknown] = breakEvenChart.plot(found({ planned_volume: null })).series;
  expect(unknown?.marks.every((it) => it.tone === undefined)).toBe(true);
});

it('shows the step when a volume needs more GPUs', async () => {
  const more = rival('Sample Cheap', 0.05, '250000000000', { more_gpus: true });
  more.break_even.gpus = 4;
  const words = (await picture(found({ rivals: [more, ...FOUR] }))).join('\n');
  expect(words).toContain('250B, 4 GPUs');
});

it('says "never" and why, and draws no bar at zero for an unknown price', async () => {
  const words = await picture(
    found({
      rivals: [rival('Sample Free', 0.01, null), ...FOUR],
      left_out: [
        { name: 'Sample Unpriced', passes: true, reason: 'The price book has no price for it.' },
        { name: 'Sample Weak', passes: false, reason: 'It has 120 of 200 cases.' },
      ],
    }),
  );
  expect(words.join('\n')).not.toMatch(/Sample (Free|Unpriced|Weak)/);
  const table = screen.getByRole('grid', { name: 'Models without a bar' });
  const row = (name: RegExp) => within(table).getByRole('row', { name });
  expect(row(/Sample Free/).textContent).toContain('Never. It costs less');
  expect(row(/Sample Unpriced/).textContent).toContain('no price');
  expect(row(/Sample Weak/).textContent).toContain('Does not count');
});

it('explains itself in place of the chart when no model passes', () => {
  render(
    <BreakEven
      rivals={found({
        outcome: 'nothing_to_compare',
        headline: 'No tested model passes',
        action: 'Test the cheaper options first.',
        rivals: [],
        left_out: [{ name: 'Sample Weak', passes: false, reason: 'It has 120 of 200 cases.' }],
      })}
    />,
  );
  expect(screen.getByText('No tested model passes')).toBeTruthy();
  expect(screen.getByText('Test the cheaper options first.')).toBeTruthy();
  expect(screen.queryByRole('figure')).toBeNull();
  expect(screen.getByRole('grid', { name: 'Models without a bar' })).toBeTruthy();
});
