import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, expect, it } from 'vitest';
import type { ScreenProps } from '../../app/feature';
import { type MyRights, RightsProvider } from '../../app/rights';
import { SampleScreen } from './SampleScreen';
import { SamplesScreen } from './SamplesScreen';
import { TraceScreen } from './TraceScreen';
import {
  AGENT,
  type Answer,
  agent,
  agents,
  counts,
  details,
  filter,
  NO_CHOICES,
  oneCase,
  overview,
  PROJECT,
  play,
  sample,
  summary,
} from './testing';
import { TracesScreen } from './TracesScreen';

function Elsewhere() {
  const { pathname } = useLocation();
  return <p>At {pathname}</p>;
}

function open(
  Screen: (props: ScreenProps) => React.ReactNode,
  { at = '/here', params = {}, mine = null as MyRights | null } = {},
) {
  render(
    <RightsProvider mine={mine}>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route
            path="/here"
            element={<Screen params={params} query={new URLSearchParams()} projectId={PROJECT} />}
          />
          <Route path="*" element={<Elsewhere />} />
        </Routes>
      </MemoryRouter>
    </RightsProvider>,
  );
}

const list = (more: Record<string, Answer> = {}): Record<string, Answer> => ({
  'GET /agents': () => [200, agents(agent())],
  'GET /counts': () => [200, { stored: 2, left_out: {}, why_none: null }],
  'GET /choices': () => [
    200,
    { ...NO_CHOICES, models: ['sample-model'], versions: [{ id: 'v-3', name: 'Claims, v3' }] },
  ],
  'GET /views': () => [200, []],
  'GET /cases': () => [200, overview({ here: counts({ free: 2 }) })],
  'GET /items': () => [
    200,
    {
      items: [
        summary('t1', 'SAMPLE: One?', { case_id: 'talk-1' }),
        summary('t2', 'SAMPLE: Two?', { case_id: 'talk-1' }),
        summary('t3', 'SAMPLE: Three?', { side: 'testing' }),
      ],
      next_cursor: null,
    },
  ],
  ...more,
});

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const fill = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
  HTMLDialogElement.prototype.showModal ??= function show(this: HTMLDialogElement) {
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

it('gives the conversations of the chosen rows one use, and says what came of it', async () => {
  let given = false;
  const calls = play(
    list({
      'GET /cases': () => [
        200,
        overview({
          here: given ? counts({ training: 1, free: 1 }) : counts({ free: 1, testing: 1 }),
          used: counts({ testing: 1 }),
          agents: [
            { agent_id: AGENT, agent_name: 'Sample: Claims agent', counts: counts({ free: 2 }) },
            { agent_id: 'b', agent_name: 'Sample: Travel agent', counts: counts() },
          ],
          not_compared: 3,
        }),
      ],
      'POST /cases/side': () => {
        given = true;
        return [200, { assigned: 1, copies: 2, already: 0, taken: 1 }];
      },
    }),
  );
  open(TracesScreen);
  expect(await screen.findByText('2 conversations')).toBeTruthy();
  expect(screen.getByText(/still comparing 3 new ones/)).toBeTruthy();
  expect(screen.getByRole('row', { name: /In a dataset or a test set 0 0 1/ })).toBeTruthy();
  const three = (await screen.findByText('SAMPLE: Three?')).closest('[role="row"]') as HTMLElement;
  expect(within(three).getByText('For testing')).toBeTruthy();

  for (const name of ['One', 'Two', 'Three']) {
    const row = screen.getByText(`SAMPLE: ${name}?`).closest('[role="row"]') as HTMLElement;
    fireEvent.click(within(row).getByRole('checkbox'));
  }
  press('Use for training');
  expect(
    await screen.findByText(
      '1 conversation, and 2 near copies: now for training. 1 conversation: left as they are, because they are for testing or kept out.',
    ),
  ).toBeTruthy();
  expect(calls.find((it) => it.call === 'POST /cases/side')?.body).toEqual({
    project_id: PROJECT,
    side: 'training',
    case_ids: ['talk-1', 'case-of-t3'],
  });
  await waitFor(() => expect(screen.getByRole('row', { name: /^Sample: Travel/ })).toBeTruthy());
  expect(calls.filter((it) => it.call === 'GET /cases').length).toBeGreaterThan(1);
  expect(screen.queryByRole('button', { name: 'Use for training' })).toBeNull();
});

it('keeps the filters in the address, with days of this computer', async () => {
  const calls = play(list());
  open(TracesScreen, {
    at: `/here?project=${PROJECT}&states=failed&states=cut_off&states=nonsense&version_id=gone`,
  });
  await screen.findByText('SAMPLE: One?');
  // Two states cannot be chosen here, but a saved view can have them.
  expect(screen.getByLabelText<HTMLSelectElement>('State').value).toBe('several');
  expect(screen.getByLabelText<HTMLSelectElement>('Version').value).toBe('gone');
  fill('First day', '2026-11-02');
  fill('Last day', '2026-11-03');
  await waitFor(() => {
    const last = calls.filter((it) => it.call === 'GET /items').at(-1)?.query;
    expect(last?.getAll('state')).toEqual(['failed', 'cut_off']);
    expect(last?.get('since')).toBe(new Date(2026, 10, 2).toISOString());
    expect(last?.get('until')).toBe(new Date(2026, 10, 4).toISOString());
  });
  expect(screen.getByLabelText<HTMLInputElement>('Last day').value).toBe('2026-11-03');
  press('Clear the filters');
  await waitFor(() =>
    expect(
      calls
        .filter((it) => it.call === 'GET /items')
        .at(-1)
        ?.query.has('since'),
    ).toBe(false),
  );
});

it('saves, opens and deletes a view', async () => {
  const saved = {
    id: 'view-1',
    name: 'What went wrong',
    filter: filter({ states: ['failed'], since: '2026-10-27T00:00:00Z' }),
    last_days: 7,
    made_by: 'Sample Person',
    made_at: '2026-11-03T09:00:00Z',
  };
  let views: object[] = [];
  const calls = play(
    list({
      'GET /views': () => [200, views],
      'PUT /views': () => {
        views = [saved];
        return [200, saved];
      },
      'DELETE /views/view-1': () => {
        views = [];
        return [204, null];
      },
    }),
  );
  open(TracesScreen);
  await screen.findByText('SAMPLE: One?');
  press('Saved views');
  expect(await screen.findByText(/No view is saved yet/)).toBeTruthy();
  expect(screen.getByText('To save a view, set the filters first.')).toBeTruthy();
  press('Close');

  fill('State', 'failed');
  press('Saved views');
  press('Save the view');
  expect(await screen.findByText('Enter a name.')).toBeTruthy();
  fill('Name', 'What went wrong');
  fill(/^Only the last/, '7');
  press('Save the view');
  await waitFor(() =>
    expect(calls.find((it) => it.call === 'PUT /views')?.body).toEqual({
      project_id: PROJECT,
      name: 'What went wrong',
      filter: { states: ['failed'] },
      last_days: 7,
    }),
  );
  expect(await screen.findByText('No answer, last 7 days')).toBeTruthy();
  press('Open the view What went wrong');
  await waitFor(() =>
    expect(
      calls
        .filter((it) => it.call === 'GET /items')
        .at(-1)
        ?.query.get('since'),
    ).toBe('2026-10-27T00:00:00Z'),
  );
  press('Saved views (1)');
  press('Delete the view What went wrong');
  await waitFor(() => expect(calls.some((it) => it.call === 'DELETE /views/view-1')).toBe(true));
});

it('takes a sample from what the filters let in', async () => {
  const calls = play(list({ 'POST /samples': () => [200, sample()] }));
  open(TracesScreen, { at: '/here?states=failed&sides=testing' });
  await screen.findByText('SAMPLE: One?');
  press('Take a sample');
  const dialog = await screen.findByRole('dialog', { name: 'Take a sample' });
  expect(within(dialog).getByText('No answer')).toBeTruthy();
  fill('How many conversations', '0');
  fill(/^Seed/, 'x');
  press('Take the sample');
  expect(await screen.findByText('Enter a whole number from 1 to 5,000.')).toBeTruthy();
  fill('How many conversations', '4');
  fill(/^Seed/, '7');
  fill('Which ones', 'agent');
  press('Take the sample');
  expect(await screen.findByText('At /traces/samples/sample-1')).toBeTruthy();
  expect(calls.find((it) => it.call === 'POST /samples')?.body).toEqual({
    project_id: PROJECT,
    filter: { states: ['failed'], sides: [] },
    size: 4,
    balance_by: 'agent',
    seed: 7,
  });
});

it('says what a balanced sample did, and uses all of it', async () => {
  const calls = play(
    list({
      'GET /samples/sample-1': () => [200, sample({ size: 10 })],
      'GET /samples/sample-1/cases': () => [
        200,
        {
          items: [
            { case_id: 'c1', trace: summary('t1', 'SAMPLE: One?') },
            { case_id: 'c2', trace: null },
          ],
          next_cursor: null,
        },
      ],
      'POST /cases/side': () => [
        409,
        { code: 'traces.not_compared', detail: 'SAMPLE: Not yet.', next_step: 'Wait.' },
      ],
    }),
  );
  open(SampleScreen, { params: { sampleId: 'sample-1' } });
  expect(await screen.findByText('Sample of 4 conversations')).toBeTruthy();
  expect(screen.getByText(/has 98% of the free cases, and 50% of the sample/)).toBeTruthy();
  expect(screen.getByText('You asked for 10, and only 90 fitted')).toBeTruthy();
  expect(screen.getByText('90 free conversations, without 3 near copies')).toBeTruthy();
  expect(screen.getByRole('row', { name: 'Sample: Travel agent 2 2', hidden: true })).toBeTruthy();
  expect(await screen.findByText('Deleted since then')).toBeTruthy();
  press('Use for testing');
  expect(await screen.findByText('SAMPLE: Not yet.')).toBeTruthy();
  expect(calls.find((it) => it.call === 'POST /cases/side')?.body).toEqual({
    project_id: PROJECT,
    side: 'testing',
    sample_id: 'sample-1',
  });
});

it('lists the samples', async () => {
  play(list({ 'GET /samples': () => [200, [sample(), sample({ id: 's2', balance_by: null })]] }));
  open(SamplesScreen);
  expect(await screen.findByText('Not balanced')).toBeTruthy();
  expect(screen.getAllByText('No answer')).toHaveLength(2);
  fireEvent.click(screen.getByText('Not balanced'));
  expect(await screen.findByText('At /traces/samples/s2')).toBeTruthy();
});

it('shows what a conversation is for, and changes it with a reason until it is used', async () => {
  let now = oneCase({ copies: 1 });
  const calls = play(
    list({
      'GET /items/trace-1': () => [200, details()],
      'GET /cases/case-of-trace-1': () => [200, now],
      'POST /cases/side': () => {
        now = oneCase({
          side: 'training',
          side_by: 'Sample Person',
          side_at: '2026-11-03T09:00:00Z',
        });
        return [200, { assigned: 1, copies: 1, already: 0, taken: 0 }];
      },
      'PUT /cases/case-of-trace-1/side': () => {
        now = oneCase({
          side: 'testing',
          can_change: false,
          used_by: 'SAMPLE test set',
          used_at: '2026-11-04T09:00:00Z',
        });
        return [200, now];
      },
    }),
  );
  open(TraceScreen, { params: { traceId: 'trace-1' } });
  expect(await screen.findByText(/Nobody has chosen a use/)).toBeTruthy();
  expect(screen.getByText(/1 other conversation asks nearly the same/)).toBeTruthy();
  press('Use for training');
  expect(await screen.findByText(/Sample Person chose this/)).toBeTruthy();

  press('Change the use');
  const dialog = await screen.findByRole('dialog', { name: 'Change what it is for' });
  const change = within(dialog).getByRole('button', { name: 'Change the use' });
  fireEvent.click(change);
  expect(await screen.findByText('Say why, for the activity log.')).toBeTruthy();
  fill('Reason', 'SAMPLE: a mistake');
  fireEvent.click(change);
  expect(await screen.findByText(/It went into “SAMPLE test set”/)).toBeTruthy();
  expect(calls.find((it) => it.call.startsWith('PUT'))?.body).toEqual({
    project_id: PROJECT,
    side: 'testing',
    reason: 'SAMPLE: a mistake',
  });
  expect(screen.queryByRole('button', { name: 'Change the use' })).toBeNull();
});

it('lets somebody look who may not change anything', async () => {
  const mine: MyRights = {
    everywhere: [],
    projects: [{ project_id: PROJECT, rights: ['look', 'read_content'] }],
  };
  play(
    list({
      'GET /items/trace-1': () => [200, details()],
      'GET /cases/case-of-trace-1': () => [200, oneCase()],
    }),
  );
  open(TracesScreen, { mine });
  expect(await screen.findByText('SAMPLE: One?')).toBeTruthy();
  expect(screen.queryByRole('checkbox')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Take a sample' })).toBeNull();
  cleanup();
  open(TraceScreen, { params: { traceId: 'trace-1' }, mine });
  expect(await screen.findByText(/Nobody has chosen a use/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Use for training' })).toBeNull();
});
