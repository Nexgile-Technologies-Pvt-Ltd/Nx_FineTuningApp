import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import skillsFile from '../../../../../../fixtures/distill/general-skills.json';
import type { General, RepairOffer, RepairReport, ReportView, Run } from './data';
import {
  type Answer,
  answers,
  estimate,
  LINE,
  NEW,
  open,
  options,
  plan,
  playEngine,
  PROJECT,
  prepare,
  press,
  prompts,
  RUN,
  run,
  type,
  withPrompts,
} from './testing';

prepare();

// What the engine says about made-up tests of general skills and made-up repairs.
const { general, repairs } = skillsFile as unknown as {
  general: Record<'dropped' | 'kept' | 'under_way' | 'not_done', General>;
  repairs: Record<NonNullable<RepairReport['verdict']> | 'under_way', RepairReport>;
};
const SECOND = '01900000-0000-7000-8000-0000000000d2';
const REPAIR = `${NEW}&repairs=${RUN}`;

const nothing = { micros: '0', currency: 'USD' };
const spent = {
  input_tokens: '0',
  output_tokens: '0',
  gpu_seconds: '0',
  amounts: [nothing],
  entries: 1,
  open_entries: 0,
  estimated_entries: 0,
};

function view(values: Partial<ReportView>): ReportView {
  return {
    report: null,
    repair: null,
    general: null,
    can_repair: false,
    repairs: [],
    teacher_cost: {
      answers: spent,
      scoring: null,
      test: spent,
      total: [nothing],
      open_entries: 0,
      hosting: 'Sample.',
    },
    teachers: [],
    can_do_without_ordinary: false,
    ...values,
  };
}

const done = run({ state: 'succeeded', step: 'report' });
const repaired = run({ ...done, repairs_run_id: SECOND, name: 'Sample repair' });

function show(values: Partial<ReportView>, state: Run = done, more = {}, others: string[] = []) {
  playEngine({
    [`GET /runs/${RUN}`]: () => [200, state],
    [`GET /runs/${RUN}/report`]: () => [200, view(values)],
    [`GET /runs/${RUN}/answers`]: () => [200, answers()],
    ...more,
  });
  return open(`/distill/runs/${RUN}`, others);
}

const offer: RepairOffer = {
  problem: null,
  first_run_id: RUN,
  first_name: 'Sample distillation',
  teacher_id: 'sample-open-student',
  base_name: 'Sample Open Student 4B',
  expert_version_id: '01900000-0000-7000-8000-0000000000aa',
  lost: ['Instructions', 'Reasoning'],
  epochs: 1,
};
const shipped = {
  ...prompts,
  id: '01900000-0000-7000-8000-0000000d5e71',
  name: 'General prompts',
  source: 'general' as const,
  count: 300,
};

const table = (name: string) => screen.findByRole('grid', { name });
const rows = async (name: string) =>
  within(await table(name))
    .getAllByRole('row')
    .slice(1);

// --- after a distillation -------------------------------------------------------------------------

it('shows general skills before and after, and offers the way back', async () => {
  const router = show({ general: general.dropped, can_repair: true });
  await screen.findByText(general.dropped.headline);
  const [all, first, second] = await rows('General skills');
  expect(all?.textContent).toMatch(
    /All together248 of 300 \(82\.7%\)186 of 300 \(62%\)Clearly worse/,
  );
  expect(first?.textContent).toContain('Clearly worse');
  expect(second?.textContent).toContain('No clear change');
  press('Win back general skills');
  await waitFor(() => expect(router.state.location.pathname).toBe('/distill/new'));
  expect(router.state.location.search).toContain(`repairs=${RUN}`);
});

it('says when a model was weak before, and calls nothing a loss', async () => {
  show({ general: general.kept });
  await screen.findByText(general.kept.headline);
  expect(screen.getByText(/was weak before any tuning in “Reasoning” \(20%\)/)).toBeTruthy();
  expect(screen.queryByText('Clearly worse')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Win back general skills' })).toBeNull();
});

it('says why there is no result, and what to do', async () => {
  show({ general: general.not_done });
  await screen.findByText(general.not_done.reason ?? '');
  expect(screen.getByText(general.not_done.next_step ?? '')).toBeTruthy();
  expect(screen.queryByRole('grid', { name: 'General skills' })).toBeNull();
});

it('says that the test is under way', async () => {
  show({ general: general.under_way });
  expect(await screen.findByText('General skills are tested now.')).toBeTruthy();
});

it('lists the repairs of a student with what they found', async () => {
  const one = {
    id: SECOND,
    name: 'Sample repair',
    state: 'succeeded' as const,
    headline: repairs.task_worse.headline,
  };
  show({ general: general.dropped, repairs: [one] });
  const link = await screen.findByRole('link', { name: 'Sample repair' });
  expect(link.getAttribute('href')).toBe(`/distill/runs/${SECOND}`);
  expect(screen.getByText(one.headline)).toBeTruthy();
});

// --- the report of a repair -----------------------------------------------------------------------

it.each(Object.entries(repairs))(
  'says about a repair what the engine says: %s',
  async (_name, it) => {
    show({ repair: it }, repaired);
    await screen.findByText(it.headline, { selector: 'strong, h3, h4, p, div' });
    if (it.next_step) expect(screen.getByText(it.next_step)).toBeTruthy();
    if (it.detail) expect(screen.getByText(it.detail)).toBeTruthy();
  },
);

it('shows a harmed task and the skills that came back side by side, and chooses nothing', async () => {
  show({ repair: repairs.task_worse }, repaired, {}, ['/evaluation', '/registry']);
  const [task] = await rows('The task before and after the repair');
  expect(task?.textContent).toMatch(
    /100 of 200 \(50%\)188 of 200 \(94%\)160 of 200 \(80%\)Clearly worseClearly better/,
  );
  const [skills] = await rows('General skills');
  expect(skills?.textContent).toMatch(/Clearly betterNo clear change/);
  expect(screen.getByText(/Nothing was chosen for you/)).toBeTruthy();
  const versions = screen.getByText(/Open the version in the model registry/);
  expect(
    within(versions)
      .getAllByRole('link')
      .map((it) => it.getAttribute('href')),
  ).toEqual(['/registry/versions/sample-version-1', '/registry/versions/sample-version-2']);
});

it('says for both versions whether they pass the rules of the line', async () => {
  show({ repair: repairs.rules_not_passed }, repaired);
  const list = await screen.findByRole('list', { name: 'Rules of the model line' });
  const [before, after] = within(list).getAllByRole('listitem');
  expect(before?.textContent).toMatch(/After the distillation.*Passes the rules/);
  expect(after?.textContent).toMatch(/After the repair.*Does not pass the rules/);
});

it('has no step for a test at the start, and names the first distillation', async () => {
  show({ repair: repairs.under_way }, run({ ...repaired, state: 'running' }));
  const link = await screen.findByRole('link', { name: 'Open the distillation that it repairs' });
  expect(link.getAttribute('href')).toBe(`/distill/runs/${SECOND}`);
  expect(screen.queryByText('Test both models')).toBeNull();
  expect(screen.getByText('Ask the teacher')).toBeTruthy();
});

it('goes on after a test that failed', async () => {
  const goOn = vi.fn((_body: unknown): Answer => [200, repaired]);
  show(
    { repair: repairs.under_way },
    run({
      ...repaired,
      state: 'paused',
      code: 'general_test_failed',
      reason: 'Sample: the test of general skills has failed.',
      next_step: 'Then go on.',
    }),
    { [`POST /runs/${RUN}/go-on`]: goOn },
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Test the student again' }));
  await waitFor(() => expect(goOn).toHaveBeenCalledOnce());
});

// --- the form -------------------------------------------------------------------------------------

function form(values: Partial<RepairOffer> = {}, more = {}) {
  playEngine({
    [`GET /runs/${RUN}`]: () => [200, done],
    [`GET /runs/${RUN}/repair`]: () => [200, { ...offer, ...values }],
    ...more,
  });
  return open(REPAIR);
}

it('repairs with the general prompts of the app, the base model as teacher and the rows of the task', async () => {
  const added = vi.fn((_body: unknown): Answer => [200, shipped]);
  const planned = vi.fn((_body: unknown): Answer => [200, plan()]);
  const started = vi.fn((_body: unknown): Answer => [201, repaired]);
  form({}, { 'POST /prompt-sets/general': added, 'POST /plan': planned, 'POST /runs': started });
  await screen.findByRole('heading', { name: 'Win back general skills' });
  expect(screen.getByText(/dropped in 2 skills: Instructions, Reasoning/)).toBeTruthy();
  // Nobody chooses the models, and there is nothing to compare with.
  for (const label of ['Teacher', 'Student', /ordinary fine-tune/, 'Test general skills too'])
    expect(screen.queryByLabelText(label)).toBeNull();

  press('Use the general prompts of the app');
  await waitFor(() =>
    expect(screen.getByLabelText<HTMLSelectElement>('Prompts').value).toBe(shipped.id),
  );
  expect(added.mock.calls[0]?.[0]).toEqual({ line_id: LINE });
  type('Budget', '25');
  press('Show the plan');
  await screen.findByRole('heading', { name: 'Plan' });
  expect(planned.mock.calls[0]?.[0]).toMatchObject({
    project_id: PROJECT,
    repairs_run_id: RUN,
    teacher_id: 'sample-open-student',
    student_id: 'sample-open-student',
    prompt_set_id: shipped.id,
    expert_version_id: offer.expert_version_id,
    every_expert_row: true,
    compare_with_ordinary: false,
    settings: { epochs: 1 },
  });
  expect(screen.getByText(/At the end it answers the test set/)).toBeTruthy();
  expect(screen.queryByText(/no ordinary fine-tune/)).toBeNull();
  press('Start the repair');
  await waitFor(() => expect(started).toHaveBeenCalledOnce());
});

it('begins with general prompts that are there already', async () => {
  form({}, { 'GET /options': () => [200, { ...options, prompt_sets: [prompts, shipped] }] });
  await screen.findByRole('heading', { name: 'Win back general skills' });
  expect(screen.getByLabelText<HTMLSelectElement>('Prompts').value).toBe(shipped.id);
  expect(screen.queryByRole('button', { name: /general prompts of the app/ })).toBeNull();
});

it('says why a student cannot be repaired', async () => {
  const problem = {
    code: 'distill.repair_too_early',
    detail: 'Sample: the distillation has not ended.',
    next_step: 'Wait for its report.',
  };
  form({ problem });
  expect(await screen.findByText(problem.detail)).toBeTruthy();
  expect(screen.queryByLabelText('Budget')).toBeNull();
});

it('leaves the test of general skills out when somebody does not want it', async () => {
  const planned = vi.fn((_body: unknown): Answer => [200, plan({ estimate })]);
  playEngine({ 'POST /plan': planned, 'GET /options': () => [200, withPrompts] });
  open(NEW);
  await screen.findByRole('heading', { name: 'Learn from a teacher' });
  fireEvent.click(screen.getByLabelText('Test general skills too'));
  type('Budget', '25');
  press('Show the plan');
  await waitFor(() => expect(planned).toHaveBeenCalledOnce());
  expect(planned.mock.calls[0]?.[0]).toMatchObject({ test_general_skills: false });
});
