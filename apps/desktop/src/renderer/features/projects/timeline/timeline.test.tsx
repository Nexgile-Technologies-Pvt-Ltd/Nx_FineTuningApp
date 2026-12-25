/** The view "Over time". The numbers are those of fixtures/timeline/line.json: v3 replaced v2 on 6 November. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import sample from '../../../../../../../fixtures/timeline/line.json';
import type { NxBridge } from '../../../../preload/contract';
import type { Bridge, EngineRequest } from '../../../../shared/bridge';
import type { Line } from '../words';
import { headlineOf, panelsOf } from './chart';
import {
  alsoChanged,
  aroundChange,
  compareQuality,
  DAY,
  driftIn,
  type LineChange,
  mostImportant,
  savedIn,
  scoredIn,
  shareIn,
  type Timeline,
} from './compare';
import { LineOverTime } from './LineOverTime';

const story = sample.timeline as unknown as Timeline;
const at = (day: string) => Date.parse(`${day}T00:00:00Z`);
const span = (first: string, last: string) => ({ from: at(first), to: at(last) + DAY });
const change = (kind: string): LineChange => {
  const found = story.changes.find((one) => one.kind === kind);
  if (!found) throw new Error(`No change of the kind ${kind}`);
  return found;
};

function Address() {
  return <output data-testid="address">{useLocation().search}</output>;
}

describe('two periods', () => {
  it('finds the planted drop at the version that caused it', () => {
    const found = mostImportant(story);
    expect(found?.change.title).toBe('v3 replaced v2');
    expect(found?.quality.verdict).toBe('lower');
    expect(headlineOf(story)).toMatchObject({
      finding: 'The quality fell from 88.6% to 70.8% after “v3 replaced v2” on Nov 6, 2026',
      tone: 'bad',
    });
    // The move, the policy and the judge are in the same days, so nobody blames v3 alone.
    expect(headlineOf(story).action).toContain('3 other changes lie in the same days.');
  });

  it('adds up only points that share no day', () => {
    const period = span('2026-10-20', '2026-11-05');
    const scored = scoredIn(story, period);
    const inside = story.quality.days.filter(
      (day) => day.rate !== null && Date.parse(day.since) >= period.from,
    );
    // Ten answers a day are scored. The 17 days hold two whole weeks, and many points that overlap.
    expect(scored?.total).toBe(140);
    expect(inside.length).toBeGreaterThan(2);
    // No point lies in five days as a whole.
    expect(scoredIn(story, span('2026-11-01', '2026-11-05'))).toBeNull();
  });

  it('takes the same number of days before and after, without the day of the change', () => {
    const around = aroundChange(story, change('version'));
    expect(around).toEqual({
      a: span('2026-10-20', '2026-11-05'),
      b: span('2026-11-07', '2026-11-23'),
    });
    // A change at midnight belongs to its day.
    const price = aroundChange(story, change('price'));
    expect(price?.b.from).toBe(at('2026-12-01'));
    expect(price?.a.to).toBe(at('2026-12-01'));
  });

  it('does not compare across another judge', () => {
    const compared = compareQuality(
      story,
      span('2026-10-04', '2026-10-17'),
      span('2026-10-21', '2026-11-04'),
    );
    expect(compared.verdict).toBe('other_judge');
    expect(compared.difference).toBeNull();
  });

  it('says that there is no clear difference when the interval contains zero', () => {
    const compared = compareQuality(
      story,
      span('2026-11-18', '2026-12-01'),
      span('2026-12-02', '2026-12-15'),
    );
    expect(compared.verdict).toBe('unclear');
    expect(compared.difference?.low).toBeLessThan(0);
    expect(compared.difference?.high).toBeGreaterThan(0);
  });

  it('counts whole days of traffic, savings and drift', () => {
    const [a, b] = [span('2026-10-20', '2026-11-05'), span('2026-11-07', '2026-11-23')];
    const all = story.traffic.days.filter(
      ({ start }) => Date.parse(start) >= a.from && Date.parse(start) < a.to,
    );
    expect(shareIn(story, a).all).toBe(all.reduce((sum, day) => sum + day.requests, 0));
    // The quiet day has nothing to compare, so it does not pull the mean down.
    expect(savedIn(story, b)?.days).toBe(16);
    expect(driftIn(story, a)).toBe(0);
    expect(driftIn(story, span('2026-12-08', '2026-12-24'))).toBeCloseTo(0.24, 2);
  });

  it('names what else changed', () => {
    const around = aroundChange(story, change('version'));
    if (!around) throw new Error('No periods');
    expect(alsoChanged(story, around, change('version')).map((one) => one.kind)).toEqual([
      'measure',
      'move',
      'policy',
    ]);
  });

  it('says so when a line has changes, but no scored answers', () => {
    const empty: Timeline = {
      ...story,
      quality: {
        ...story.quality,
        days: [],
        nothing: {
          reason: 'No live answer has a score.',
          next_step: 'Switch on the live checks.',
          screen_path: '/monitoring',
        },
      },
    };
    expect(headlineOf(empty)).toMatchObject({
      finding: 'Nobody knows how good the live answers are',
      action: 'Switch on the live checks.',
    });
  });
});

describe('the panels', () => {
  const panel = (id: string) => {
    const found = panelsOf(story).find((one) => one.id === id);
    if (!found) throw new Error(`No panel ${id}`);
    return found;
  };

  it('has the number of answers behind every point of the quality', () => {
    const marks = panel('quality').plot.series.flatMap((one) => one.marks);
    expect(marks.length).toBeGreaterThan(60);
    expect(marks.every((mark) => typeof mark.count === 'number')).toBe(true);
  });

  it('leaves a gap on the quiet day, and breaks the line where the judge changed', () => {
    const v3 = panel('quality').plot.series.find((one) => one.name === 'v3');
    const quiet = v3?.marks.filter((mark) => mark.y === null) ?? [];
    expect(quiet.map((mark) => new Date(Number(mark.x)).toISOString().slice(0, 10))).toEqual([
      '2026-11-17',
    ]);
    const v2 = panel('quality').plot.series.find((one) => one.name === 'v2');
    expect(v2?.marks.filter((mark) => mark.apart)).toHaveLength(1);
  });

  it('gives a version the same colour in every panel', () => {
    const colours = (id: string) =>
      Object.fromEntries(panel(id).plot.series.map((one) => [one.name, one.colour]));
    expect(colours('quality')).toEqual(colours('traffic'));
    expect(new Set(Object.values(colours('traffic'))).size).toBe(2);
  });

  it('says where the numbers begin, and why', () => {
    expect(panel('quality').begins).toEqual({
      at: at('2026-10-03'),
      why: 'Older numbers were removed after 60 days, by the rule for them.',
    });
  });

  it('shows money in its currency, not in millionths', () => {
    const { plot } = panel('savings');
    const first = plot.series[0]?.marks[0];
    expect(first?.y).toBeCloseTo(0.08, 6);
    expect(plot.y.format?.(first?.y as number)).toBe('$0.080');
  });
});

describe('on the screen', () => {
  let asked: string[];
  let answer: { status: number; body: unknown };

  const LINE = { id: story.line_id, project_id: story.project_id, name: 'Claims' } as Line;

  async function open(address = '/?view=time', heading = 'Compare two periods') {
    render(
      <MemoryRouter initialEntries={[address]}>
        <LineOverTime line={LINE} />
        <Address />
      </MemoryRouter>,
    );
    await screen.findByRole('heading', { name: heading });
  }
  const address = () => new URLSearchParams(screen.getByTestId('address').textContent ?? '');
  const result = () => screen.getByRole('grid', { name: 'Period B against period A' });
  const day = (name: string, label: string) =>
    within(screen.getByRole('group', { name })).getByLabelText(label);

  beforeAll(() => {
    HTMLDialogElement.prototype.showModal = function show() {
      this.open = true;
    };
    HTMLDialogElement.prototype.close = function close() {
      this.open = false;
    };
    Element.prototype.scrollIntoView = () => undefined;
    globalThis.ResizeObserver ??= class {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
  });

  beforeEach(() => {
    asked = [];
    answer = { status: 200, body: story };
    const request: Bridge['request'] = async ({ path }: EngineRequest) => {
      asked.push(path);
      return {
        status: answer.status,
        contentType: 'application/json',
        body: JSON.stringify(answer.body),
      };
    };
    window.nx = { request } as unknown as NxBridge;
    // jsdom has no layout. The marks of the changes get a width, and the plots get none.
    vi.spyOn(Element.prototype, 'clientWidth', 'get').mockImplementation(function width(
      this: Element,
    ) {
      return this.classList.contains('nx-timeline') ? 1000 : 0;
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    window.nx = undefined;
  });

  it('shows the finding, the sample data and the days before and after the change', async () => {
    await open();
    expect(asked).toEqual([`/api/v1/projects/lines/${story.line_id}/timeline?days=90`]);
    expect(screen.getByText(/^The quality fell from 88.6% to 70.8%/)).toBeTruthy();
    expect(
      screen.getByText('These names and numbers are made up. They are not results.'),
    ).toBeTruthy();
    const [, quality, , share] = within(result()).getAllByRole('row');
    expect(quality?.textContent).toContain('88.6% of 140 scored answers');
    expect(quality?.textContent).toContain('70.8% of 130 scored answers');
    expect(quality?.textContent).toContain('B is worse');
    expect(share?.textContent).toMatch(/50% of \d+ requests/);
    expect(screen.getByText(/^These 4 things changed/)).toBeTruthy();
  });

  it('opens both of two changes within minutes, and the way to each of them', async () => {
    await open();
    fireEvent.click(
      screen.getByRole('button', { name: /^2 changes, Nov 6, 2026: v3 replaced v2/ }),
    );
    const panel = screen.getByRole('dialog', { name: '2 changes' });
    expect(within(panel).getByRole('link', { name: 'Open v3' }).getAttribute('href')).toBe(
      change('version').screen_path,
    );
    expect(
      within(panel).getByRole('link', { name: 'Open the routing policy' }).getAttribute('href'),
    ).toBe('/router/policy');
    expect(within(panel).getByText('v3 did better on the test set.')).toBeTruthy();
  });

  it('compares the days before and after a change, and keeps them in the address', async () => {
    await open();
    fireEvent.click(screen.getByRole('button', { name: /^Dec 1, 2026: A new price/ }));
    const panel = screen.getByRole('dialog', { name: 'What changed' });
    fireEvent.click(within(panel).getByRole('button', { name: 'Compare before and after' }));
    expect(screen.queryByRole('dialog', { name: 'What changed' })).toBeNull();
    expect(address().get('b')).toBe('2026-12-01_2026-12-24');
    expect(address().get('a')).toBe('2026-11-07_2026-11-30');
    await waitFor(() =>
      expect(document.activeElement?.textContent).toContain('Compare two periods'),
    );
  });

  it('opens the comparison of a link', async () => {
    await open('/?view=time&a=2026-11-18_2026-12-01&b=2026-12-02_2026-12-15');
    expect(within(result()).getByText('No clear difference')).toBeTruthy();
    expect(screen.getByLabelText('Before and after a change')).toHaveProperty('value', '');
  });

  it('refuses periods that overlap or lie outside, at the field', async () => {
    await open();
    fireEvent.change(day('Period B', 'First day'), { target: { value: '2026-11-04' } });
    expect(screen.getByText(/^Period A has some of these days too/)).toBeTruthy();
    expect(screen.queryByRole('grid', { name: 'Period B against period A' })).toBeNull();
    fireEvent.change(day('Period B', 'First day'), { target: { value: '2026-11-08' } });
    expect(result()).toBeTruthy();
    fireEvent.change(day('Period A', 'First day'), { target: { value: '2026-01-01' } });
    expect(screen.getByText('Choose days from Sep 26, 2026 to Dec 24, 2026.')).toBeTruthy();
    fireEvent.change(day('Period A', 'First day'), { target: { value: '' } });
    expect(screen.getByText('Choose a day.')).toBeTruthy();
  });

  it('asks for a longer time', async () => {
    await open();
    fireEvent.change(screen.getByLabelText('Time'), { target: { value: '366' } });
    await waitFor(() => expect(asked.at(-1)).toContain('days=366'));
    expect(address().get('days')).toBe('366');
  });

  it('says why a panel is empty, and leads to the page for it', async () => {
    const reason = {
      reason: 'No requests came in.',
      next_step: 'Connect an app to the gateway.',
      screen_path: '/router',
    };
    const nothing = { days: [], begins: null, nothing: reason };
    answer.body = {
      ...story,
      is_sample_data: false,
      changes: [],
      quality: { ...story.quality, ...nothing },
      drift: { ...story.drift, ...nothing },
      traffic: { ...story.traffic, ...nothing },
      savings: { ...story.savings, ...nothing },
    };
    await open('/', 'Net savings');
    expect(screen.getByText('There is no data to show yet.')).toBeTruthy();
    expect(screen.getAllByText(/No requests came in\. Connect an app/)).toHaveLength(4);
    expect(
      screen.getAllByRole('link', { name: 'Open the page for it' })[0]?.getAttribute('href'),
    ).toBe('/router');
    expect(
      screen.queryByText('These names and numbers are made up. They are not results.'),
    ).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Compare two periods' })).toBeNull();
  });

  it('gives today its place, although today has no numbers yet', async () => {
    const now = '2026-12-24T14:20:00Z';
    answer.body = { ...story, until: now, whole_days_until: '2026-12-24T00:00:00Z' };
    await open();
    const time = screen.getByRole('group', { name: 'Stretch of time' });
    expect(time.textContent).toContain('Sep 26, 2026 to Dec 24, 2026, 90 days');
    expect(screen.getByText(/^Time range: .* to Dec 24, 2026, 2:20\sPM \(UTC\)$/)).toBeTruthy();
    fireEvent.change(day('Period B', 'Last day'), { target: { value: '2026-12-24' } });
    expect(screen.getByText('Choose days from Sep 26, 2026 to Dec 23, 2026.')).toBeTruthy();
  });

  it('shows an error with the way to try again', async () => {
    answer = {
      status: 503,
      body: {
        type: 'about:blank',
        title: 'Not available',
        status: 503,
        code: 'core.not_available',
        detail: 'The live checks do not answer.',
        next_step: 'Try again in a minute.',
      },
    };
    render(
      <MemoryRouter>
        <LineOverTime line={LINE} />
      </MemoryRouter>,
    );
    expect(await screen.findByText(/The live checks do not answer\./)).toBeTruthy();
    expect(screen.getByRole('button', { name: /again/i })).toBeTruthy();
  });
});
