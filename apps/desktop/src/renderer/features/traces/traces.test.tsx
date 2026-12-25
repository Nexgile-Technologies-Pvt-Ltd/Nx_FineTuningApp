import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it } from 'vitest';
import type { ScreenProps } from '../../app/feature';
import { CaptureScreen } from './CaptureScreen';
import { TraceScreen } from './TraceScreen';
import { AGENT, agent, agents, details, PROJECT, play, said, summary } from './testing';
import { TracesScreen } from './TracesScreen';

function open(Screen: (props: ScreenProps) => React.ReactNode, params = {}, projectId = PROJECT) {
  render(
    <MemoryRouter initialEntries={['/here']}>
      <Routes>
        <Route
          path="/here"
          element={
            <Screen
              params={params}
              query={new URLSearchParams()}
              {...(projectId ? { projectId } : {})}
            />
          }
        />
        <Route path="*" element={<p>Another screen</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const choose = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
  // jsdom has no dialogs yet.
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

const numbers = (more: object = {}) => ({ stored: 0, left_out: {}, why_none: null, ...more });

it('lists the traces, and says what was not stored', async () => {
  const calls = play({
    'GET /agents': () => [200, agents(agent())],
    'GET /counts': () => [200, numbers({ stored: 2, left_out: { no_consent: 3, held_back: 1 } })],
    'GET /items': () => [
      200,
      {
        items: [
          summary('t1', 'SAMPLE: One?'),
          summary('t2', 'SAMPLE: Two?', { answer: '', state: 'failed' }),
          summary('t3', 'SAMPLE: Three?', { answer: '' }),
        ],
        next_cursor: null,
      },
    ],
  });
  open(TracesScreen);
  const row = (await screen.findByText('SAMPLE: Two?')).closest('[role="row"]') as HTMLElement;
  expect(within(row).getByText('No answer')).toBeTruthy();
  expect(screen.getAllByText('Called a tool')).toHaveLength(1);
  expect(await screen.findByText('4 requests were not stored')).toBeTruthy();
  expect(screen.getByText('No consent').parentElement?.textContent).toContain('3');

  choose('State', 'failed');
  press('More filters');
  choose('From', 'langfuse');
  choose('Rating', 'mixed');
  choose('Agent', AGENT);
  await waitFor(() => {
    const last = calls.filter((it) => it.call === 'GET /items').at(-1);
    expect(last?.query.getAll('state')).toEqual(['failed']);
    expect(last?.query.getAll('origin')).toEqual(['langfuse']);
    expect(last?.query.getAll('opinion')).toEqual(['mixed']);
    expect(last?.query.get('agent_id')).toBe(AGENT);
  });
});

it('says why there are no traces, and what to do', async () => {
  play({
    'GET /agents': () => [200, agents(agent())],
    'GET /counts': () => [200, numbers({ why_none: 'Capture is off for every agent.' })],
    'GET /items': () => [200, { items: [], next_cursor: null }],
  });
  open(TracesScreen);
  expect(await screen.findByText('No traces yet')).toBeTruthy();
  expect(await screen.findByText('Capture is off for every agent.')).toBeTruthy();
  choose('State', 'cut_off');
  expect(await screen.findByText('No trace matches')).toBeTruthy();
  press('Clear the filters');
  expect(await screen.findByText('No traces yet')).toBeTruthy();
});

it('needs a project', () => {
  for (const Screen of [TracesScreen, CaptureScreen, TraceScreen]) {
    play({});
    open(Screen, { traceId: 't' }, '');
    expect(screen.getByText('No project is open')).toBeTruthy();
    cleanup();
  }
});

it('shows a trace with its tools, its talk and what is missing in it', async () => {
  play({
    'GET /items/trace-1': () => [
      200,
      details({
        messages: [
          said('user', 'SAMPLE: Look at <b>this</b>', { kind: 'image' }),
          said('assistant', { kind: 'tool_call', name: 'look_up', text: '{"a": 1}' }),
          said('tool', { kind: 'tool_result', call_id: 'call-1', text: 'open' }),
          said('assistant'),
        ],
        state: 'cut_off',
        language_known: false,
        conversation: [
          { id: 'trace-0', at: '2026-11-02T08:00:00Z', question: 'SAMPLE: Before?' },
          { id: 'trace-1', at: '2026-11-02T09:00:00Z', question: 'SAMPLE: Now?' },
        ],
      }),
    ],
  });
  open(TraceScreen, { traceId: 'trace-1' });
  // What a person wrote is shown as it is, and never becomes part of the page.
  expect(await screen.findByText('SAMPLE: Look at <b>this</b>')).toBeTruthy();
  expect(screen.getByText(/An image was here/)).toBeTruthy();
  expect(screen.getByText('look_up')).toBeTruthy();
  expect(screen.getByText('{"a": 1}')).toBeTruthy();
  expect(
    screen.getByText('The answer ended before it was complete.', { exact: false }),
  ).toBeTruthy();
  expect(screen.getByText(/not sure about the language/)).toBeTruthy();
  expect(screen.getByText('2 requests in this talk')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'SAMPLE: Before?' })).toBeTruthy();
  expect(screen.queryByRole('link', { name: 'SAMPLE: Now?' })).toBeNull();
  expect(screen.getByText('email: 2')).toBeTruthy();
  expect(screen.getByText('1.5 s')).toBeTruthy();
});

it('deletes a trace after a question', async () => {
  let refuse = true;
  const calls = play({
    'GET /items/trace-1': () => [200, details()],
    'DELETE /items/trace-1': () =>
      refuse
        ? [
            409,
            {
              title: 'No',
              status: 409,
              code: 'x.y',
              detail: 'A legal hold protects this.',
              next_step: 'Ask an admin.',
            },
          ]
        : [204, null],
  });
  open(TraceScreen, { traceId: 'trace-1' });
  fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
  const dialog = screen.getByRole('alertdialog');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Delete the trace' }));
  expect(await within(dialog).findByText('A legal hold protects this.')).toBeTruthy();
  refuse = false;
  fireEvent.click(within(dialog).getByRole('button', { name: 'Delete the trace' }));
  expect(await screen.findByText('Another screen')).toBeTruthy();
  expect(calls.filter((it) => it.call.startsWith('DELETE'))).toHaveLength(2);
});

it('says that a trace is gone', async () => {
  play({
    'GET /items/trace-1': () => [
      404,
      {
        title: 'Not found',
        status: 404,
        code: 'traces.not_found',
        detail: 'This trace is not here any more.',
        next_step: 'Open the list of traces again.',
      },
    ],
  });
  open(TraceScreen, { traceId: 'trace-1' });
  expect(await screen.findByText('This trace is not here any more.')).toBeTruthy();
});

it('switches capture on for one agent', async () => {
  let now = agent();
  const calls = play({
    'GET /agents': () => [200, agents(now)],
    [`PUT /agents/${AGENT}/capture`]: (_, body) => {
      now = agent(body as object, {
        changed_by: 'Sample Person',
        changed_at: '2026-11-02T09:00:00Z',
      });
      return [200, now];
    },
  });
  open(CaptureScreen);
  expect(await screen.findByText('Nothing is stored')).toBeTruthy();
  press('Change');
  expect(screen.queryByLabelText('Delete each trace after')).toBeNull();
  fireEvent.click(screen.getByLabelText('Requests that say yes'));
  fireEvent.change(screen.getByLabelText('Delete each trace after'), { target: { value: '0' } });
  press('Save');
  expect(await screen.findByText('Write a whole number from 1 to 3,650.')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Delete each trace after'), { target: { value: '14' } });
  press('Save');
  expect(await screen.findByText('Requests that say yes are stored')).toBeTruthy();
  expect(await screen.findByText('14 days')).toBeTruthy();
  expect(screen.getByText(/Changed by Sample Person/)).toBeTruthy();
  expect(calls.find((it) => it.call.startsWith('PUT'))?.body).toEqual({
    is_on: true,
    needs_yes: true,
    reason: '',
    keep_days: 14,
    local_only: true,
  });
});

it('asks why everybody agreed', async () => {
  const calls = play({
    'GET /agents': () => [200, agents(agent({ is_on: true }))],
    [`PUT /agents/${AGENT}/capture`]: (_, body) => [200, agent(body as object)],
  });
  open(CaptureScreen);
  fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
  fireEvent.click(screen.getByLabelText('All requests'));
  press('Save');
  expect(await screen.findByText(/^Write down why everybody/)).toBeTruthy();
  choose('Why everybody has agreed', 'It is in their contract. Made up.');
  press('Save');
  await waitFor(() => expect(calls.filter((it) => it.call.startsWith('PUT'))).toHaveLength(1));
  expect(calls.find((it) => it.call.startsWith('PUT'))?.body).toMatchObject({
    needs_yes: false,
    reason: 'It is in their contract. Made up.',
  });
});

it('says that nothing is captured while personal data cannot be removed', async () => {
  play({
    'GET /agents': () => [
      200,
      { ...agents(agent({ is_on: true })), problem: 'The clean-up does not work.' },
    ],
  });
  open(CaptureScreen);
  expect(await screen.findByText('Nothing is captured now')).toBeTruthy();
  expect(screen.getByText('The clean-up does not work.')).toBeTruthy();
});

it('needs an agent first', async () => {
  play({ 'GET /agents': () => [200, agents()] });
  open(CaptureScreen);
  expect(await screen.findByText('No agent yet')).toBeTruthy();
});
