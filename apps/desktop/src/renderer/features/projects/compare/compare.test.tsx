/** The view "Compare". The numbers are those of fixtures/compare: v5 in 4 bits loses on dental claims. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import layered from '../../../../../../../fixtures/compare/layer-changes.json';
import builds from '../../../../../../../fixtures/compare/precisions.json';
import taught from '../../../../../../../fixtures/compare/student-and-teacher.json';
import type { NxBridge } from '../../../../preload/contract';
import type { Bridge, EngineRequest } from '../../../../shared/bridge';
import { type MyRights, RightsProvider } from '../../../app/rights';
import type { Line } from '../words';
import {
  type BuildColumn,
  type LayerChanges,
  type LayerVersion,
  type Precisions,
  pairCases,
  partOf,
  type RunCaseEntry,
  type Taught,
} from './data';
import { LineCompare } from './LineCompare';

const precisions = builds.value as unknown as Precisions;
const learned = taught.value as unknown as Taught;
const layers = layered.value as unknown as LayerChanges;
const line = {
  id: precisions.line_id,
  project_id: 'p1',
  read_only_reason: null,
} as unknown as Line;

const withBuild = (bits: number, changes: Partial<BuildColumn>): Precisions => ({
  ...precisions,
  builds: precisions.builds.map((one) => (one.bits === bits ? { ...one, ...changes } : one)),
});
const untested: Partial<BuildColumn> = {
  state: 'not_tested',
  reason: 'It has not been tested.',
  run_id: null,
  tested_at: null,
  score: null,
  difference: null,
  change: null,
  slices: [],
};

const entry = (id: string, subject: string, slice = 'Dental claims'): RunCaseEntry =>
  ({
    case_id: id,
    question: `Question ${id}`,
    slice,
    results: { subject },
  }) as unknown as RunCaseEntry;

describe('the same cases in two tests', () => {
  it('are paired by their ID, and put into the four parts', () => {
    const pairs = pairCases(
      [entry('a', 'passed'), entry('b', 'passed'), entry('c', 'failed'), entry('d', 'failed')],
      [entry('d', 'failed'), entry('c', 'passed'), entry('b', 'failed'), entry('a', 'passed')],
    );
    expect(pairs.map((one) => [one.id, partOf(one)])).toEqual([
      ['a', 'both_right'],
      ['b', 'only_student'],
      ['c', 'only_teacher'],
      ['d', 'both_wrong'],
    ]);
  });

  it('count as the engine counts them when a result is missing', () => {
    // No result of the student counts as wrong. No result of the teacher leaves the case out.
    const pairs = pairCases(
      [entry('a', 'error'), entry('b', 'passed'), entry('c', 'passed')],
      [entry('a', 'passed'), entry('b', 'waiting')],
    );
    expect(pairs.map((one) => [one.id, partOf(one)])).toEqual([['a', 'only_teacher']]);
  });
});

class Refused {
  constructor(
    readonly status: number,
    readonly body: object,
  ) {}
}

/** Answers as the engine does: the numbers only of the versions that were asked for. */
const layersFor =
  (changes = layers.changes, versions = layers.versions) =>
  (path: string) => {
    const query = new URL(path, 'http://engine').searchParams;
    const asked = [query.get('version_id'), query.get('against_id')];
    return {
      ...layers,
      versions,
      changes: changes.filter((change) => asked.includes(change.version_id)),
    };
  };
const versionOf = (name: string) =>
  layers.versions.find((one) => one.name === name) as LayerVersion;

function Address() {
  return <output data-testid="address">{useLocation().search}</output>;
}

describe('the view', () => {
  const answers: Record<string, unknown> = {};
  const sent: EngineRequest[] = [];
  const asked = () => sent.map(({ path }) => path);

  beforeAll(() => {
    class Watch {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal('ResizeObserver', Watch);
    vi.stubGlobal('matchMedia', () => ({
      matches: false,
      addEventListener() {},
      removeEventListener() {},
    }));
    HTMLDialogElement.prototype.showModal = function showModal() {
      this.setAttribute('open', '');
    };
    HTMLDialogElement.prototype.close = function close() {
      this.removeAttribute('open');
    };
  });

  beforeEach(() => {
    sent.length = 0;
    for (const name of Object.keys(answers)) delete answers[name];
    answers['/precisions'] = precisions;
    answers['/student-and-teacher'] = learned;
    answers['/layers'] = layersFor();
    answers['POST /evaluation/runs'] = { id: 'new-run' };
    const request: Bridge['request'] = async (one: EngineRequest) => {
      sent.push(one);
      const { method = 'GET', path } = one;
      const key = Object.keys(answers)
        .toSorted((a, b) => b.length - a.length)
        .find((name) =>
          name.startsWith('POST ')
            ? method === 'POST' && path.includes(name.slice(5))
            : method === 'GET' && path.includes(name),
        );
      const found = key === undefined ? undefined : answers[key];
      const body = typeof found === 'function' ? found(path) : found;
      if (body instanceof Refused) {
        return {
          status: body.status,
          contentType: 'application/json',
          body: JSON.stringify(body.body),
        };
      }
      return {
        status: body === undefined ? 404 : 200,
        contentType: 'application/json',
        body: JSON.stringify(body ?? { code: 'missing', message: `No answer for ${path}` }),
      };
    };
    window.nx = { request } as unknown as NxBridge;
    vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(0);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    window.nx = undefined;
  });

  const show = (address = '/', mine: MyRights | null = null) =>
    render(
      <MemoryRouter initialEntries={[address]}>
        <RightsProvider mine={mine}>
          <LineCompare line={line} />
          <Address />
        </RightsProvider>
      </MemoryRouter>,
    );
  const chart = async (id: string) =>
    await waitFor(() => {
      const found = document.querySelector<HTMLElement>(`[data-chart="${id}"]`);
      if (!found) throw new Error(`No chart ${id}`);
      return found;
    });
  const table = () => screen.findByRole('grid', { name: 'Builds of this version' });

  it('shows memory, speed and score of each build, and says that they are made up', async () => {
    show();
    const rows = within(await table()).getAllByRole('row');
    expect(rows).toHaveLength(4);
    expect(rows[3]?.textContent).toContain('4 bits, v5AWQ');
    expect(rows[3]?.textContent).toContain('4.8 GB, measured');
    expect(rows[3]?.textContent).toContain('71 tokens per second');
    expect(rows[3]?.textContent).toContain('83.1%, clearly fewer than the original');
    expect(rows[3]?.textContent).toContain('226 of 272 cases');
    expect((await chart('precision-scores')).textContent).toContain('“Dental claims” loses most');
    expect(screen.getAllByText('Sample data').length).toBeGreaterThan(1);
  });

  it('runs a missing test with the same cases and the same settings', async () => {
    answers['/precisions'] = withBuild(4, untested);
    const settings = { temperature: 0.2, max_output_tokens: 300, seed: 7, repeats: 3 };
    answers['/evaluation/runs/'] = { run: { subject: { settings } } };
    show();
    const row = within(await table()).getAllByRole('row')[3];
    expect(row?.textContent).toContain('Not tested');
    fireEvent.click(await screen.findByRole('button', { name: 'Run test for v5' }));
    const dialog = await screen.findByRole('dialog', { name: 'Test v5 in 4 bits' });
    await within(dialog).findByText(/Sample: Claims triage cases, version 2/);
    expect(dialog.textContent).toContain('uses up one more of the few runs');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Run test' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const posted = sent.find((one) => one.method === 'POST');
    expect(JSON.parse(String(posted?.body))).toMatchObject({
      test_set_id: precisions.test?.id,
      test_set_version: 2,
      include_blind: true,
      subject: { version_id: precisions.builds[2]?.version_id, ...settings },
    });
    // The list is read again, so that the place says "Tested now".
    await waitFor(() =>
      expect(asked().filter((path) => path.includes('/precisions'))).toHaveLength(2),
    );
  });

  it('asks for a test set when no build was tested yet', async () => {
    answers['/precisions'] = {
      ...precisions,
      test: null,
      builds: precisions.builds.map((one) => ({ ...one, ...untested })),
    };
    const set = (id: string, kind: string) => ({ test_set: { id, name: id, version: 4, kind } });
    answers['/evaluation/test-sets'] = { items: [set('Harm', 'safety'), set('Claims', 'quality')] };
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Run test for v3' }));
    const dialog = await screen.findByRole('dialog', { name: 'Test v3 in 16 bits' });
    const choice = await within(dialog).findByRole('combobox', { name: /Test set/ });
    expect(
      within(choice)
        .getAllByRole('option')
        .map((one) => one.textContent),
    ).toEqual(['Claims, version 4']);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Run test' }));
    await waitFor(() => expect(sent.some((one) => one.method === 'POST')).toBe(true));
    // Nobody spends a look at the blind part without having asked for it.
    const posted = sent.find((one) => one.method === 'POST');
    expect(JSON.parse(String(posted?.body))).toMatchObject({
      test_set_id: 'Claims',
      include_blind: false,
    });
    expect(document.querySelector('[data-chart="precision-scores"]')).toBeNull();
  });

  it('refuses the scores of a build that answered other cases, and says why', async () => {
    const reason = 'It was tested with version 1 of “Claims”. The others answered version 2.';
    answers['/precisions'] = withBuild(8, {
      ...untested,
      state: 'other_test',
      reason,
      run_id: 'r1',
    });
    show();
    const row = within(await table()).getAllByRole('row')[2];
    expect(row?.textContent).toContain('Tested with other cases');
    expect(row?.textContent).toContain(reason);
    expect(row?.textContent).not.toContain('%');
    expect(await screen.findByRole('button', { name: 'Run test for v4' })).toBeTruthy();
  });

  it('does not offer a test to somebody who may only look, or while one runs', async () => {
    answers['/precisions'] = withBuild(4, untested);
    show('/', { everywhere: ['look'], projects: [] });
    await table();
    expect(screen.queryByRole('button', { name: /Run test/ })).toBeNull();
    cleanup();
    answers['/precisions'] = withBuild(4, {
      ...untested,
      state: 'testing',
      reason: 'It is tested now: 12 of 272 cases are done.',
      run_id: 'r9',
    });
    show();
    const row = within(await table()).getAllByRole('row')[3];
    expect(row?.textContent).toContain('12 of 272 cases are done');
    expect(screen.queryByRole('button', { name: /Run test/ })).toBeNull();
  });

  it('does not rank speeds from different devices', async () => {
    const speed = {
      tokens_per_second: 9,
      device: 'Sample CPU',
      measured_at: '2026-12-20T09:00:00Z',
    };
    answers['/precisions'] = withBuild(4, { speed });
    show();
    expect((await chart('precision-speed')).textContent).toContain(
      'These speeds cannot be ranked, because they were measured on 2 different devices',
    );
  });

  it('offers a chart for the evidence pack only when its model is a version', async () => {
    answers['/student-and-teacher'] = { ...learned, student_version_id: null };
    show();
    const attach = async (id: string) => {
      fireEvent.click(within(await chart(id)).getByRole('button', { name: 'Export' }));
      const item = await screen.findByRole('menuitem', { name: /Attach to evidence pack/ });
      const words = item.closest('[role="menu"]')?.textContent;
      fireEvent.keyDown(item, { key: 'Escape' });
      return words;
    };
    const blocked = 'Open this chart from a model version to attach it.';
    expect(await attach('precision-scores')).not.toContain(blocked);
    await waitFor(() => expect(screen.queryByRole('menuitem')).toBeNull());
    expect(await attach('teacher-agreement')).toContain(blocked);
  });

  it('says why there is nothing to compare', async () => {
    answers['/precisions'] = {
      ...precisions,
      builds: [],
      nothing: {
        reason: 'No version has a smaller build.',
        next_step: 'Make one.',
        screen_path: null,
      },
    };
    const nothing = {
      reason: 'No model of this line has learned from a teacher.',
      next_step: 'Start a distillation.',
      screen_path: '/distill',
    };
    answers['/student-and-teacher'] = {
      ...learned,
      run_id: null,
      runs: [],
      no_cases: nothing,
      no_steps: nothing,
    };
    show();
    expect(await screen.findByText('No version has a smaller build.')).toBeTruthy();
    expect(await screen.findAllByText(nothing.reason)).toHaveLength(1);
    expect(screen.getByRole('link', { name: 'Open the distillations' })).toBeTruthy();
  });

  it('flags agreement as a problem where the teacher is often wrong', async () => {
    show();
    const found = await chart('teacher-agreement');
    expect(found.textContent).toMatch(/it is a problem that the student agrees with the teacher/);
    expect(found.textContent).toMatch(/“Same result” is the share of test cases/);
    expect((await chart('teacher-steps')).textContent).toMatch(/closest to its teacher at step 42/);
  });

  it('compares only written answers when the teacher gives no token scores', async () => {
    show();
    expect(await screen.findByText('Only the written answers are compared')).toBeTruthy();
    cleanup();
    answers['/student-and-teacher'] = {
      ...learned,
      has_token_scores: true,
      token_steps: learned.steps.map((it) => ({
        step: it.step,
        same: 0.7,
        is_result: it.is_result,
      })),
    };
    show();
    expect((await chart('teacher-steps')).textContent).toContain('Same first choice');
    expect(screen.queryByText('Only the written answers are compared')).toBeNull();
  });

  it('shows the training of a student whose teacher scored each word and wrote no answers', async () => {
    answers['/student-and-teacher'] = {
      ...learned,
      has_token_scores: true,
      steps: [],
      token_steps: [
        { step: 10, same: 0.41, is_result: false },
        { step: 20, same: 0.68, is_result: true },
      ],
    };
    show();
    const { textContent } = await chart('teacher-steps');
    expect(textContent).toContain('came closer to its teacher, from 41% to 68%');
    expect(textContent).toContain('held-back questions');
    expect(textContent).not.toContain('Likelihood of the teacher');
  });

  it('shows apart where only the student is right, page by page', async () => {
    const page = (path: string) => {
      const isStudent = path.includes(String(learned.student_run_id));
      const isSecond = path.includes('cursor=next');
      const items = isSecond
        ? [entry('c', isStudent ? 'passed' : 'failed', 'Motor claims')]
        : [entry('a', 'passed'), entry('b', isStudent ? 'passed' : 'failed')];
      return { items, next_cursor: isSecond ? null : 'next', total: 3, hidden_blind_cases: 5 };
    };
    answers['/cases'] = page;
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Show these cases' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'The student is right, and the teacher is wrong',
    });
    await within(dialog).findByText(/^2 cases/);
    expect(dialog.textContent).toContain('5 cases of the blind part count too');
  });

  it('keeps the choices in the address, apart from those of the other views', async () => {
    const more = { id: 'run-2', name: 'Second distillation', created_at: '2026-12-02T00:00:00Z' };
    answers['/student-and-teacher'] = { ...learned, runs: [...learned.runs, more] };
    answers['/precisions'] = {
      ...precisions,
      originals: [...precisions.originals, { version_id: 'v-1', name: 'v1', builds: 1 }],
    };
    // `version` belongs to the view "Data".
    show('/?view=compare&version=a-dataset');
    fireEvent.change(await screen.findByRole('combobox', { name: 'Distillation' }), {
      target: { value: 'run-2' },
    });
    fireEvent.change(await screen.findByRole('combobox', { name: 'Version' }), {
      target: { value: 'v-1' },
    });
    await waitFor(() =>
      expect(screen.getByTestId('address').textContent).toContain(
        '?view=compare&version=a-dataset&distil=run-2&build=v-1',
      ),
    );
    await waitFor(() => expect(asked().at(-1)).toMatch(/version_id=v-1|run_id=run-2/));
    expect(asked().some((path) => path.includes('a-dataset'))).toBe(false);
  });

  describe('what an adapter changed', () => {
    const first = () => screen.findByRole('combobox', { name: 'Version to look at' });
    const second = () => screen.findByRole('combobox', { name: 'Compare with' });
    const choose = async (field: () => Promise<HTMLElement>, name: string) =>
      fireEvent.change(await field(), { target: { value: versionOf(name).version_id } });
    const [v3, v2] = [versionOf('v3'), versionOf('v2')];

    it('reads no adapter before someone has chosen a version', async () => {
      show();
      await first();
      const paths = asked().filter((path) => path.includes('/layers'));
      expect(paths.length).toBeGreaterThan(0);
      expect(paths.some((path) => path.includes('version_id'))).toBe(false);
      expect(screen.queryByRole('combobox', { name: 'Compare with' })).toBeNull();
    });

    it('shows one adapter, and then two, with the limits below both charts', async () => {
      show();
      await choose(first, 'v3');
      const one = await chart('layer-changes');
      expect(one.textContent).toContain('v3 changed layer 13 most');
      await choose(second, 'v2');
      await waitFor(async () =>
        expect((await chart('layer-changes')).textContent).toContain(
          'v3 changed the model 2.2 times as much as v2',
        ),
      );
      for (const id of ['layer-changes', 'module-changes']) {
        const { textContent } = await chart(id);
        expect(textContent).toContain('It does not explain why the model answers as it does');
        expect(textContent).toContain('Not trained in v3: layers 0 to 3');
      }
      expect(screen.getByTestId('address').textContent).toBe(
        `?layers=${v3.version_id}&against=${v2.version_id}`,
      );
    });

    it('offers no version on another base model for the comparison, and says why', async () => {
      const versions = layers.versions.map((one) =>
        one.name === 'v2'
          ? { ...one, base_digest: 'f'.repeat(64), base_name: 'SAMPLE other model' }
          : one.name === 'v1'
            ? { ...one, is_adapter: false }
            : one,
      );
      answers['/layers'] = layersFor(layers.changes, versions);
      show(`/?layers=${v3.version_id}`);
      const options = within(await second()).getAllByRole<HTMLOptionElement>('option');
      const blocked = options.filter((option) => option.disabled).map((it) => it.textContent);
      expect(blocked).toHaveLength(2);
      expect(blocked[0]).toMatch(/v2.*trained on SAMPLE other model/);
      expect(blocked[1]).toMatch(/v1.*has no adapter/);
    });

    it('lets go of the second version when it does not fit the new first one', async () => {
      const versions = layers.versions.map((one) =>
        one.name === 'v5' ? { ...one, base_digest: 'f'.repeat(64) } : one,
      );
      answers['/layers'] = layersFor(layers.changes, versions);
      show(`/?layers=${v3.version_id}&against=${v2.version_id}`);
      await choose(first, 'v5');
      await waitFor(() =>
        expect(screen.getByTestId('address').textContent).toBe(
          `?layers=${versionOf('v5').version_id}`,
        ),
      );
    });

    it('says what it would need for a model without an adapter, and leads to its parent', async () => {
      const [measured] = layers.changes;
      if (!measured) throw new Error('no change');
      const whole = {
        ...measured,
        version_id: v2.version_id,
        name: 'v2',
        total: null,
        layers: [],
        unmeasured: {
          reason: 'v2 holds whole weights and no adapter.',
          needs: 'The chart would need the adapter as it was before the merge.',
          parent_version_id: v3.version_id,
        },
      };
      answers['/layers'] = layersFor([measured, whole]);
      show(`/?layers=${v2.version_id}`);
      await screen.findByText('v2 holds whole weights and no adapter.');
      expect(document.body.textContent).toContain('the adapter as it was before the merge');
      expect(document.querySelector('[data-chart="layer-changes"]')).toBeNull();
      fireEvent.click(screen.getByRole('button', { name: 'Look at v3, which it was made from' }));
      expect((await chart('layer-changes')).textContent).toContain('v3 changed layer 13 most');
    });

    it('shows why a version was not opened, and still offers the others', async () => {
      const normal = layersFor();
      answers['/layers'] = (path: string) =>
        path.includes(`version_id=${v2.version_id}`)
          ? new Refused(409, {
              code: 'registry.signature_invalid',
              title: 'v2 is not signed',
              detail: 'v2 is not signed.',
              next_step: 'Sign it again, or choose another version.',
            })
          : normal(path);
      show(`/?layers=${v2.version_id}`);
      await screen.findByText(/v2 is not signed/);
      expect(document.body.textContent).toContain('Sign it again, or choose another version.');
      expect(document.querySelector('[data-chart="layer-changes"]')).toBeNull();
      await choose(first, 'v3');
      expect((await chart('layer-changes')).textContent).toContain('v3 changed layer 13 most');
    });
  });
});
