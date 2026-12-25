import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../../shared/bridge';
import { OpenPathsContext } from '../../../app/open-paths';
import { FitScreen } from '../FitScreen';
import type { Finding, Verdict } from './words';

const PROJECT = '0193f000-0000-7000-8000-000000000001';
const LINE = '0193f000-0000-7000-8000-000000000002';
const UNKNOWN = {
  narrowness: 'unknown',
  facts: 'unknown',
  form: 'unknown',
  citation: 'unknown',
  per_person: 'unknown',
  rules: 'unknown',
} as const;

/** Made-up answers. */
const examples: Finding = {
  rule: 'enough_examples',
  title: 'There are enough usable examples',
  outcome: 'failed',
  detail: '“Sample letters” has 42 usable examples.',
  value: '42',
  limit: 'at least 100',
  points_to: 'not_yet',
};
const rules: Finding = {
  rule: 'rules_are_settled',
  title: 'The rules for a right answer are settled',
  outcome: 'unknown',
  detail: 'Nobody has said whether the rules for a right answer are settled.',
  value: null,
  limit: null,
  points_to: 'not_yet',
};
const owner: Finding = {
  rule: 'has_owner',
  title: 'Somebody owns the model line',
  outcome: 'passed',
  detail: 'Sample Owner owns this model line.',
  value: 'Sample Owner',
  limit: null,
  points_to: null,
};
const notYet: Verdict = {
  id: '0193f000-0000-7000-8000-000000000003',
  line_id: LINE,
  verdict: 'not_yet',
  is_no: true,
  decided_at: '2026-12-25T10:00:00Z',
  rules_version: '1',
  headline: 'Do not fine-tune yet. 2 things are missing.',
  decided_by: examples,
  findings: [owner, rules, examples],
  next_step: {
    text: 'Add at least 58 examples with a checked answer.',
    action: 'open_datasets',
  },
  missing: ['Add at least 58 examples with a checked answer.', 'Write the rules down.'],
  warnings: ['The facts change a few times a year.'],
  changed_since: [],
  scores: [
    { name: 'Volume', points: null, detail: 'It is not known.' },
    { name: 'Narrowness', points: 2, detail: 'It is one kind of work.' },
  ],
  facts: { owner: 'Sample Owner', answers: UNKNOWN },
  limits: { usable_examples: 100, test_cases: 30 },
};
const yes: Verdict = {
  ...notYet,
  id: '0193f000-0000-7000-8000-000000000004',
  verdict: 'fine_tune',
  is_no: false,
  headline: 'Fine-tune. The task fits, nothing cheaper passes, and it pays back.',
  decided_by: owner,
  findings: [owner],
  missing: [],
  warnings: [],
  next_step: { text: 'Start a training run.', action: 'open_training' },
};

interface Engine {
  verdicts: Verdict[];
  start: Record<string, unknown>;
  alerts?: unknown[];
  sent: { path: string; body: Record<string, unknown> }[];
}
let engine: Engine;

const start = (more: Record<string, unknown>) => ({
  allowed: false,
  code: 'verdict_is_no',
  reason: `${notYet.headline} ${examples.detail}`,
  next_step: notYet.next_step.text,
  verdict_id: notYet.id,
  override_id: null,
  estimate_id: null,
  notes: [],
  ...more,
});

function answer(path: string): unknown {
  switch (path) {
    case '/api/v1/fit/lines':
      return [{ id: LINE, name: 'Sample letters', is_archived: false }];
    case '/api/v1/fit/start-check':
      return engine.start;
    case '/api/v1/fit/alerts':
      return engine.alerts ?? [];
    case '/api/v1/fit/verdicts':
      return engine.verdicts;
    case '/api/v1/fit/verdicts/questions':
      return {
        answers: UNKNOWN,
        hints: [{ about: 'form', text: '30 of 30 answers are JSON.', suggests: 'fixed' }],
        limits: notYet.limits,
      };
    case '/api/v1/pricing/prices':
      return new Promise(() => {}); // the other parts have tests of their own
    case '/api/v1/fit/limits':
      return notYet.limits;
    case '/api/v1/fit/watch':
    case '/api/v1/fit/checks':
    case '/api/v1/fit/baselines':
      return new Promise(() => {}); // the tab has tests of its own
    default:
      return [];
  }
}

beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn();
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
});
afterEach(cleanup);

function open(more: Partial<Engine> = {}) {
  engine = {
    verdicts: [],
    start: start({ code: 'no_verdict', reason: 'Nobody has checked yet.', verdict_id: null }),
    sent: [],
    ...more,
  };
  const request: Bridge['request'] = async ({ method, path, body }) => {
    const [place = ''] = path.split('?');
    if (method === 'POST') {
      engine.sent.push({ path: place, body: JSON.parse(String(body)) });
      if (place === '/api/v1/fit/verdicts') {
        engine.verdicts = [notYet];
        engine.start = start({});
      }
    }
    return {
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(await answer(place)),
    };
  };
  window.nx = { request, api: {}, files: {} } as unknown as Bridge;
  render(
    <OpenPathsContext.Provider value={new Set(['/datasets', '/training'])}>
      <MemoryRouter>
        <FitScreen params={{}} query={new URLSearchParams()} projectId={PROJECT} />
      </MemoryRouter>
    </OpenPathsContext.Provider>,
  );
}

it('asks six questions, says what the data shows, and then gives the answer', async () => {
  open();
  const refusal = await screen.findByRole('group', {
    name: 'No run may start for this model line',
  });
  expect(within(refusal).getByText('Nobody has checked yet.')).toBeTruthy();
  // nobody can overrule an answer that was never given
  expect(within(refusal).queryByRole('button', { name: 'Overrule this' })).toBeNull();
  expect(await screen.findAllByLabelText('I do not know')).toHaveLength(6);
  expect(screen.getByText(/30 of 30 answers are JSON/).textContent).toContain(
    'That suggests “A label, a number, or the same fields each time”.',
  );
  fireEvent.click(screen.getByLabelText('One kind of work'));
  fireEvent.click(screen.getByLabelText('Hardly ever'));
  fireEvent.click(screen.getByRole('button', { name: 'Decide' }));
  expect(await screen.findByRole('group', { name: notYet.headline })).toBeTruthy();
  expect(engine.sent).toEqual([
    {
      path: '/api/v1/fit/verdicts',
      body: {
        line_id: LINE,
        answers: { ...UNKNOWN, narrowness: 'one', facts: 'stable' },
      },
    },
  ]);
});

it('says “no” with the rule, the number, the limit and the next step', async () => {
  open({ verdicts: [notYet], start: start({}) });
  const refusal = await screen.findByRole('group', { name: notYet.headline });
  expect(within(refusal).getByText(examples.title)).toBeTruthy();
  expect(within(refusal).getByText(`${examples.detail} The limit is at least 100.`)).toBeTruthy();
  expect(within(refusal).getByText(notYet.next_step.text)).toBeTruthy();
  expect(within(refusal).getByRole('button', { name: 'Open the datasets' })).toBeTruthy();
  expect(within(refusal).getByRole('button', { name: 'Overrule this' })).toBeTruthy();
  expect(screen.getByText('Write the rules down.')).toBeTruthy();
  expect(screen.getByText('The facts change a few times a year.')).toBeTruthy();
  const table = screen.getByRole('grid', { name: 'Every rule and what it found' });
  const row = within(table).getByText(rules.title).closest('[role="row"], tr') as HTMLElement;
  expect(row.textContent).toContain('Not known');
  expect(row.textContent).toContain('Not yet');
  expect(screen.getByText('2 of 2. Speaks for tuning')).toBeTruthy();
});

it('offers no button for a screen that this version does not have', async () => {
  const router: Verdict = { ...notYet, next_step: { text: 'Send it.', action: 'open_router' } };
  open({ verdicts: [router], start: start({ next_step: 'Send it.' }) });
  const refusal = await screen.findByRole('group', { name: notYet.headline });
  expect(within(refusal).getByText('Send it.')).toBeTruthy();
  expect(within(refusal).queryByRole('button', { name: 'Open the router' })).toBeNull();
});

it('says yes, what has changed since, and keeps the earlier answers', async () => {
  open({
    verdicts: [{ ...yes, changed_since: ['The examples have changed.'] }, notYet],
    start: start({
      allowed: true,
      code: 'fits',
      reason: yes.headline,
      next_step: '',
      notes: ['The answer is out of date.', 'The examples have changed.'],
    }),
  });
  expect(await screen.findByText(yes.headline)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Open the training runs' })).toBeTruthy();
  expect(screen.getByText('This answer is out of date')).toBeTruthy();
  const earlier = screen.getByRole('grid', { name: 'Earlier answers' });
  expect(within(earlier).getByText('Not yet')).toBeTruthy();
  expect(within(earlier).getByText(examples.detail)).toBeTruthy();
});

it('names the estimate when it has turned a “yes” into a block', async () => {
  open({
    verdicts: [yes],
    start: start({
      code: 'no_saving',
      reason: 'Tuning costs more than it saves.',
      next_step: 'Compare with another model.',
    }),
  });
  const refusal = await screen.findByRole('group', {
    name: 'No run may start for this model line',
  });
  expect(
    within(refusal).getByText('A run starts only when it saves more than it costs.'),
  ).toBeTruthy();
  fireEvent.click(within(refusal).getByRole('button', { name: 'Open cost and payback' }));
  await waitFor(() =>
    expect(
      screen.getByRole('tab', { name: 'Cost and payback' }).getAttribute('aria-selected'),
    ).toBe('true'),
  );
});

it('changes the limits only with a reason', async () => {
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Change the limits' }));
  const dialog = await screen.findByRole('dialog');
  const field = within(dialog).getByLabelText('Fewest usable examples');
  fireEvent.change(field, { target: { value: '0' } });
  const send = within(dialog).getByRole('button', { name: 'Change the limits' });
  fireEvent.click(send);
  expect(await within(dialog).findByText('Enter a whole number from 1 to 1,000,000.')).toBeTruthy();
  expect(within(dialog).getByText('Write why this project needs other limits.')).toBeTruthy();
  expect(engine.sent).toEqual([]);
  fireEvent.change(field, { target: { value: '250' } });
  fireEvent.change(within(dialog).getByLabelText('Why'), { target: { value: 'Made up.' } });
  fireEvent.click(send);
  await waitFor(() => expect(engine.sent).toHaveLength(1));
  expect(engine.sent[0]?.body).toEqual({
    project_id: PROJECT,
    limits: { usable_examples: 250, test_cases: 30 },
    reason: 'Made up.',
  });
});

it('leads from an alert to what has changed', async () => {
  open({
    verdicts: [notYet],
    start: start({}),
    alerts: [
      {
        check_id: '0193f000-0000-7000-8000-000000000005',
        line_id: LINE,
        line_name: 'Sample letters',
        since: '2026-12-25T10:00:00Z',
        headline: 'The answer is “Not yet” now',
        detail: 'The price of a sample fell by 86%.',
        answer_before: 'fine_tune',
        answer: 'not_yet',
        advice: null,
      },
    ],
  });
  expect(await screen.findByText('The answer is “Not yet” now')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Show what changed' }));
  const tab = await screen.findByRole('tab', { name: 'Baseline and changes' });
  await waitFor(() => expect(tab.getAttribute('aria-selected')).toBe('true'));
});
