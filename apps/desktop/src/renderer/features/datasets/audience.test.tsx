import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { Audience, AudienceCheck, Callers, Party } from './api';
import {
  type Answer,
  details,
  ID,
  open,
  playEngine,
  prepare,
  sent,
  teacher,
  version,
} from './testing';

prepare();

// Made-up data.
const LINE = '01900000-0000-7000-8000-000000000011';
const board: Party = { kind: 'group', name: 'Board', login: 'board' };
const sales: Party = { kind: 'group', name: 'Sales', login: 'sales' };

const audience: Audience = {
  known: true,
  everyone: false,
  outside_too: false,
  is_empty: false,
  groups: ['Board'],
  people: [],
  people_count: 4,
  limits: [
    {
      parties: [board],
      is_unknown: false,
      without_login: ['Site owners'],
      documents: ['Salaries.pdf'],
      document_count: 3,
    },
  ],
  limit_count: 1,
  limited_by: ['Salaries.pdf'],
  document_count: 9,
  unknown_count: 0,
  rows_without_document: 0,
  computed_at: '2026-12-25T09:00:00Z',
};

const callers: Callers = {
  parties: [{ kind: 'project', name: 'The people of this project', login: null }],
  said_by: null,
  said_at: null,
  overrides: [],
};

const fine: AudienceCheck = {
  allowed: true,
  reasons: [],
  next_step: null,
  is_stated: false,
  gaps: [],
  narrowed: [],
};

const reason = 'The app does not see that all people in “Sales” may see “Salaries.pdf”.';
const refused: AudienceCheck = {
  ...fine,
  allowed: false,
  is_stated: true,
  reasons: [reason],
  gaps: [{ party: sales, documents: ['Salaries.pdf'], document_count: 1, override_id: null }],
};

function play(
  found: { audience?: Partial<Audience>; callers?: Partial<Callers>; check?: AudienceCheck } = {},
  more: Record<string, Answer | (() => Answer)> = {},
  line: string | null = LINE,
) {
  return playEngine({
    ...teacher(true),
    [`GET /versions/${ID}`]: [200, { ...details, version: { ...version, line_id: line } }],
    [`GET /versions/${ID}/runs`]: [200, []],
    [`GET /versions/${ID}/audience`]: [200, { ...audience, ...found.audience }],
    [`GET /versions/${ID}/audience/check`]: [200, found.check ?? fine],
    [`GET /versions/${ID}/audience/parties`]: [200, [board, sales]],
    [`GET /lines/${LINE}/callers`]: [200, { ...callers, ...found.callers }],
    [`PUT /lines/${LINE}/callers`]: [200, callers],
    [`POST /versions/${ID}/audience/overrides`]: [200, fine],
    ...more,
  });
}

const start = () => open(`/datasets/versions/${ID}?part=audience`);

it('says who may see everything, and which documents limit it', async () => {
  play();
  start();
  expect(await screen.findByText('Board', { selector: 'strong' })).toBeDefined();
  expect(screen.getByText(/4 people now/)).toBeDefined();
  expect(screen.getByRole('cell', { name: 'Salaries.pdf and 2 more' })).toBeDefined();
  expect(screen.getByText(/does not know their login: Site owners/)).toBeDefined();
  expect(await screen.findByText(/Nobody has said this yet/)).toBeDefined();
});

it('names the documents when nobody may see all of them', async () => {
  play({
    audience: {
      is_empty: true,
      known: false,
      groups: [],
      limited_by: ['Scan.pdf'],
      unknown_count: 1,
      rows_without_document: 2,
    },
  });
  start();
  expect(await screen.findByText('Only the people of this project')).toBeDefined();
  expect(screen.getByText('Scan.pdf')).toBeDefined();
  expect(screen.getByText(/2 rows name no document/)).toBeDefined();
  expect(screen.getByRole('link', { name: 'Say it at their source' })).toBeDefined();
});

it('saves who can ask, and asks for a reason when a model is live', async () => {
  let answers = 0;
  const request = play(
    {},
    {
      [`PUT /lines/${LINE}/callers`]: () => {
        answers += 1;
        return answers === 1
          ? [
              409,
              {
                code: 'datasets.audience_too_wide',
                title: 'Conflict',
                status: 409,
                detail: `A model of this line answers real users now. ${reason}`,
                next_step: 'Choose fewer people, or say why they may use it all the same.',
              },
            ]
          : [200, callers];
      },
    },
  );
  start();
  fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
  const dialog = within(await screen.findByRole('dialog'));
  fireEvent.click(dialog.getByLabelText('These groups and people'));
  fireEvent.click(dialog.getByRole('button', { name: 'Save' }));
  expect(await dialog.findByText('Choose a group, or enter somebody.')).toBeDefined();
  fireEvent.click(dialog.getByLabelText('Sales'));
  fireEvent.change(dialog.getByLabelText(/Others/), {
    target: { value: 'ana@example.com\nteam-7\n' },
  });
  fireEvent.click(dialog.getByRole('button', { name: 'Save' }));
  expect(await dialog.findByText(/answers real users now/)).toBeDefined();
  fireEvent.change(await dialog.findByLabelText('Why may they use it all the same?'), {
    target: { value: 'The board agreed.' },
  });
  fireEvent.click(dialog.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(sent(request, 'PUT', `/lines/${LINE}/callers`)).toEqual({
    parties: [
      sales,
      { kind: 'person', name: 'ana@example.com', login: 'ana@example.com' },
      { kind: 'group', name: 'team-7', login: 'team-7' },
    ],
    reason: 'The board agreed.',
  });
});

it('shows why a model must not answer them, and allows it only with a reason', async () => {
  const request = play({ check: refused, callers: { parties: [sales], said_by: 'Kim' } });
  start();
  expect(await screen.findByText(reason)).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Allow it with a reason' }));
  const dialog = within(await screen.findByRole('dialog'));
  fireEvent.click(dialog.getByRole('button', { name: 'Allow it' }));
  expect(await dialog.findByText('Write a reason.')).toBeDefined();
  fireEvent.change(dialog.getByLabelText('Reason'), { target: { value: 'They all signed.' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Allow it' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(sent(request, 'POST', `/versions/${ID}/audience/overrides`)).toEqual({
    line_id: LINE,
    reason: 'They all signed.',
  });
});

it('shows a decision, and takes it back', async () => {
  const override = '01900000-0000-7000-8000-0000000000f1';
  const kept = {
    id: override,
    version_id: ID,
    reason: 'They all signed.',
    allowed: [
      { party: sales, documents: ['Salaries.pdf'], document_count: 1, override_id: override },
    ],
    made_by: 'Kim',
    made_at: '2026-12-25T10:00:00Z',
    ended_by: null,
    ended_at: null,
  };
  const request = play(
    {
      callers: {
        parties: [sales],
        said_by: 'Kim',
        said_at: '2026-12-25T09:30:00Z',
        overrides: [kept],
      },
      check: { ...fine, is_stated: true, gaps: kept.allowed },
    },
    { [`POST /audience/overrides/${override}/end`]: [200, kept] },
  );
  start();
  expect(await screen.findByText('Allowed by a person, with a reason')).toBeDefined();
  expect(screen.getByText('Sales: Salaries.pdf')).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: /Take back the decision/ }));
  await waitFor(() =>
    expect(
      request.mock.calls.some(([it]) => it.path.endsWith(`/audience/overrides/${override}/end`)),
    ).toBe(true),
  );
});

it('warns when somebody lost their access, and says that nothing stops by itself', async () => {
  play({ check: { ...fine, narrowed: ['Salaries.pdf'] } });
  start();
  expect(
    await screen.findByText('Fewer people may see 1 document than when this version was frozen'),
  ).toBeDefined();
  expect(screen.getByText(/It stays on until you decide/)).toBeDefined();
  expect(screen.getByRole('link', { name: 'the page about access' })).toBeDefined();
});

it('has nothing to compare when the dataset belongs to no model line', async () => {
  play({}, {}, null);
  start();
  expect(await screen.findByText(/belongs to no model line/)).toBeDefined();
});
