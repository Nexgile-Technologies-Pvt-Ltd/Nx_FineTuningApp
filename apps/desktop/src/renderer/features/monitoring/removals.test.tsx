import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { type MyRights, RightsProvider } from '../../app/rights';
import { RemovalScreen } from './RemovalScreen';
import { RemovalsScreen } from './RemovalsScreen';
import {
  endOfDay,
  type Removal,
  type RemovalItem,
  type RemovalLine,
  type SpellingsToConfirm,
  wrongDay,
} from './removals';

const PROJECT = '01900000-0000-7000-8000-000000000001';
const ID = '01900000-0000-7000-8018-000000000071';
const CLAIMS = '01900000-0000-7000-8000-000000000011';
const FRAUD = '01900000-0000-7000-8000-000000000012';
const SEARCHED = '2026-12-03T09:00:00Z';
const NAME = 'Anna Example';

const item = (
  kind: RemovalItem['item']['kind'],
  name: string,
  more: Partial<RemovalItem['item']> = {},
  rest: Partial<Omit<RemovalItem, 'item'>> = {},
): RemovalItem => ({
  item: {
    kind,
    id: `${kind} ${name}`,
    name,
    why: 'It was withdrawn.',
    line_id: null,
    count: 0,
    total: 0,
    blind: 0,
    keys: [],
    status: '',
    is_in_service: false,
    is_gone: false,
    held: null,
    digest: null,
    since: null,
    ...more,
  },
  outcome: 'open',
  detail: null,
  left: [],
  certificate_id: null,
  at: null,
  ...rest,
});

const line = (id: string, name: string, more: Partial<RemovalLine> = {}): RemovalLine => ({
  line_id: id,
  line_name: name,
  versions: 2,
  in_service: ['v2'],
  can_replace: true,
  choice: null,
  until: null,
  refresh_id: null,
  ...more,
});

const removal = (
  state: Removal['about']['state'],
  more: Partial<Omit<Removal, 'about'>> & { about?: Partial<Removal['about']> } = {},
): Removal => ({
  searched_at: SEARCHED,
  request: 'By letter.',
  items: [],
  lines: [],
  notes: [],
  screen_path: null,
  can_cancel: false,
  has_rest: false,
  decided_by: null,
  decided_at: null,
  decision_reason: null,
  end_reason: null,
  report: null,
  ...more,
  about: {
    id: ID,
    project_id: PROJECT,
    kind: 'documents',
    title: 'Request 12',
    state,
    asked_by: 'Sample user',
    asked_at: '2026-12-03T08:59:00Z',
    waits_for: null,
    next_step: null,
    risk_until: null,
    ended_at: null,
    ...more.about,
  },
});

const builder: MyRights = {
  everywhere: [],
  projects: [{ project_id: PROJECT, rights: ['look', 'build'] }],
};

type Bridge = NonNullable<Window['nx']>;
type Answers = Record<string, [number, unknown]>;

const REMOVAL = `/monitoring/removals/${ID}`;

function playEngine(what: ReactNode, answers: Answers, mine: MyRights | null = null) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const [address = ''] = path.replace('/api/v1', '').split('?');
    const [status, body] = answers[`${method} ${address}`] ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  const saveFile = vi.fn(async () => true);
  window.nx = {
    request,
    saveFile,
    events: { subscribe: () => () => undefined },
  } as unknown as Bridge;
  render(
    <MemoryRouter>
      <RightsProvider mine={mine}>{what}</RightsProvider>
    </MemoryRouter>,
  );
  return {
    saveFile,
    sent: () =>
      request.mock.calls
        .map(([call]) => call)
        .filter((it) => it.method !== 'GET')
        .map((it) => [
          `${it.method} ${it.path.replace('/api/v1/monitoring/removals', '')}`,
          it.body ? JSON.parse(it.body) : null,
        ]),
  };
}

const showList = (answers: Answers = {}, projectId: string | null = PROJECT) =>
  playEngine(<RemovalsScreen params={{}} query={new URLSearchParams()} projectId={projectId} />, {
    'GET /monitoring/removals': [200, []],
    ...answers,
  });
const showOne = (loaded: Removal, answers: Answers = {}, mine: MyRights | null = null) =>
  playEngine(
    <RemovalScreen params={{ id: ID }} query={new URLSearchParams()} projectId={PROJECT} />,
    { [`GET ${REMOVAL}`]: [200, loaded], ...answers },
    mine,
  );

const button = (name: string | RegExp) => screen.getByRole('button', { name });
const press = (name: string | RegExp) => fireEvent.click(button(name));
const box = (name: string | RegExp) => screen.getByRole('checkbox', { name }) as HTMLInputElement;
const fill = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const group = (name: RegExp) => within(screen.getByRole('group', { name }));

/** A day some weeks from now, as the date field gives it. */
const soon = () => {
  const day = new Date(Date.now() + 40 * 24 * 3600 * 1000);
  return [day.getFullYear(), day.getMonth() + 1, day.getDate()]
    .map((it) => String(it).padStart(2, '0'))
    .join('-');
};

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function showModal() {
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

it('takes a day as whole, and only within one year', () => {
  const end = new Date(endOfDay('2026-12-31'));
  expect([end.getFullYear(), end.getMonth(), end.getDate(), end.getHours()]).toEqual([
    2027, 0, 1, 0,
  ]);
  expect(wrongDay('')).toBe('Choose a day.');
  expect(wrongDay('2020-01-01')).toMatch(/from today on/);
  expect(wrongDay('2999-01-01')).toMatch(/within one year/);
  expect(wrongDay(soon())).toBeNull();
});

it('lists the removals with what each one waits for', async () => {
  const { about } = removal('working', {
    about: { waits_for: 'The new version of “Claims” is ready.' },
  });
  showList({ 'GET /monitoring/removals': [200, [about]] });
  expect(await screen.findByText('Request 12')).toBeTruthy();
  expect(screen.getByText('Removes')).toBeTruthy();
  expect(screen.getByText('The new version of “Claims” is ready.')).toBeTruthy();
});

it('starts nothing without a project', async () => {
  showList({}, null);
  expect(await screen.findByText('Nothing was removed yet')).toBeTruthy();
  expect(button('Remove documents').getAttribute('aria-disabled')).toBe('true');
  expect(screen.getAllByText(/Open a project first/).length).toBeGreaterThan(0);
});

it('starts with the chosen documents, also when the search shows others', async () => {
  const document = { id: 'd1', name: 'Letter.pdf', path: 'post/Letter.pdf' };
  const { sent } = showList({
    'GET /sources/documents': [200, { items: [document], next_cursor: null, total: 1 }],
    'POST /monitoring/removals/documents': [201, removal('searching')],
  });
  await screen.findByText('Nothing was removed yet');
  press('Remove documents');
  expect(button('Search what they touched').getAttribute('aria-disabled')).toBe('true');
  fireEvent.click(await screen.findByRole('checkbox', { name: /Letter\.pdf/ }));
  expect(screen.getByText(/1 document chosen/)).toBeTruthy();
  press('Search what they touched');
  expect(await screen.findAllByText('Write a title.')).toBeTruthy();
  fill(/^Title/, ' Request 12 ');
  press('Search what they touched');
  await waitFor(() =>
    expect(sent()).toEqual([
      [
        'POST /documents',
        {
          project_id: PROJECT,
          document_ids: ['d1'],
          title: 'Request 12',
          request: '',
          with_copies: true,
        },
      ],
    ]),
  );
});

it('starts with the names of a person, one in each line', async () => {
  const { sent } = showList({ 'POST /monitoring/removals/person': [201, removal('searching')] });
  await screen.findByText('Nothing was removed yet');
  press('Remove a person');
  fill(/^Title/, 'Request 13');
  press('Search for the name');
  expect(await screen.findAllByText('Write the first name and the family name.')).toBeTruthy();
  fill(/^Names of one person/, `${NAME}\n\n anna@example.com `);
  press('Search for the name');
  await waitFor(() =>
    expect(sent()).toEqual([
      [
        'POST /person',
        {
          project_id: PROJECT,
          names: [NAME, 'anna@example.com'],
          title: 'Request 13',
          request: '',
        },
      ],
    ]),
  );
});

const spelling = (
  text: string,
  documents: string[],
  isLikely: boolean,
  kind: SpellingsToConfirm['suggested'][number]['spelling']['kind'],
): SpellingsToConfirm['suggested'][number] => ({
  spelling: {
    text,
    kind,
    count: 2,
    documents,
    in_rows: 1,
    in_cases: 0,
    example: `… said ${text} yesterday …`,
  },
  is_likely: isLikely,
});
const found: SpellingsToConfirm = {
  suggested: [
    spelling(NAME, ['d1', 'd2'], true, 'same'),
    spelling('Example', ['d3'], false, 'alone'),
  ],
  documents: [
    { id: 'd1', name: 'Letter.pdf', folder: 'post' },
    { id: 'd2', name: 'List.pdf', folder: '' },
    { id: 'd3', name: 'Handbook.pdf', folder: '' },
  ],
};
const person = removal('to_confirm', { can_cancel: true, about: { kind: 'person' } });

it('lets a person confirm the spellings and the documents', async () => {
  const { sent } = showOne(person, {
    [`GET ${REMOVAL}/spellings`]: [200, found],
    [`POST ${REMOVAL}/confirm`]: [200, removal('searching')],
  });
  await screen.findByRole('group', { name: 'Spellings' });
  // Only the likely one is chosen beforehand. A family name alone can be somebody else.
  expect([box(/^Anna Example/).checked, box(/^Example/).checked]).toEqual([true, false]);
  expect(screen.getByText('… said Example yesterday …')).toBeTruthy();
  expect(screen.getByText(/In 2 documents and 1 row\./)).toBeTruthy();
  expect(screen.queryByRole('checkbox', { name: /Handbook/ })).toBeNull();
  fireEvent.click(box(/^Example/));
  fireEvent.click(box(/^List\.pdf/));
  press('Confirm and make the plan');
  await waitFor(() =>
    expect(sent()).toEqual([
      [`POST /${ID}/confirm`, { spellings: [NAME, 'Example'], document_ids: ['d1', 'd3'] }],
    ]),
  );
});

it('confirms nothing without a spelling', async () => {
  showOne(person, { [`GET ${REMOVAL}/spellings`]: [200, found] });
  fireEvent.click(await screen.findByRole('checkbox', { name: /^Anna Example/ }));
  expect(screen.getByText('No document has a chosen spelling in it.')).toBeTruthy();
  expect(button('Confirm and make the plan').getAttribute('aria-disabled')).toBe('true');
});

it('shows no spelling to somebody who may not read the documents', async () => {
  showOne(person, { [`GET ${REMOVAL}/spellings`]: [200, found] }, builder);
  expect(await screen.findByText(/Somebody who may read the documents/)).toBeTruthy();
  expect(screen.queryByText(new RegExp(NAME))).toBeNull();
});

const plan = removal('to_decide', {
  items: [
    item('version', 'Claims, v2', { line_id: CLAIMS, is_in_service: true }),
    item('dataset', '“Claims”, version 1', { count: 3, total: 40, why: '3 rows.' }),
    item('document', 'Letter.pdf', { held: 'A legal hold protects this.' }),
    item('copy', 'Claims, v1', { since: SEARCHED }, { outcome: 'noted' }),
  ],
  lines: [
    line(CLAIMS, 'Claims'),
    line(FRAUD, 'Fraud', { versions: 1, in_service: [], can_replace: false }),
  ],
  notes: [{ what: 'Training runs', why: 'They keep checkpoints.', days: null }],
  can_cancel: true,
});

it('shows the plan, with the documents first, and the legal hold', async () => {
  showOne(plan);
  const table = await screen.findByRole('grid', { name: 'What is affected' });
  const kinds = within(table)
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('gridcell')[0]?.textContent);
  expect(kinds).toEqual(['Document', 'Dataset version', 'Model version', 'Exported copy']);
  expect(within(table).getByText('3 of 40 rows')).toBeTruthy();
  expect(within(table).getByText('In service')).toBeTruthy();
  expect(screen.getByText('A legal hold protects some of this')).toBeTruthy();
  expect(screen.getByText('Letter.pdf: A legal hold protects this.')).toBeTruthy();
  expect(screen.getByText(/They keep checkpoints/)).toBeTruthy();
});

it('needs a choice for each model line, a day for a risk, and a reason', async () => {
  const { sent } = showOne(plan, { [`POST ${REMOVAL}/decide`]: [200, removal('working')] });
  await screen.findByRole('grid', { name: 'What is affected' });
  press('Begin the removal');
  expect((await screen.findAllByText('Choose one.')).length).toBeGreaterThan(1);
  expect(sent()).toEqual([]);
  // Nothing affected is live in the second line, so nothing has to be replaced.
  const claims = group(/^Claims: 2 affected versions/);
  const fraud = group(/^Fraud: 1 affected version/);
  expect(fraud.getByText(/there is nothing to replace/)).toBeTruthy();
  fireEvent.click(claims.getByRole('radio', { name: /A new version first/ }));
  fireEvent.click(fraud.getByRole('radio', { name: /Keep them/ }));
  fill(/^Reason/, 'The document was withdrawn.');
  press('Begin the removal');
  expect((await screen.findAllByText('Choose a day.')).length).toBeGreaterThan(0);
  const day = soon();
  fill(/^Last day/, day);
  press('Begin the removal');
  await waitFor(() =>
    expect(sent()).toEqual([
      [
        `POST /${ID}/decide`,
        {
          lines: [
            { line_id: CLAIMS, choice: 'replace', until: null },
            { line_id: FRAUD, choice: 'keep', until: endOfDay(day) },
          ],
          searched_at: SEARCHED,
          reason: 'The document was withdrawn.',
        },
      ],
    ]),
  );
});

it('says why the engine refuses a decision', async () => {
  const refusal = {
    code: 'monitoring.removal_state',
    title: 'Not now',
    detail: 'The app searched again since you saw the plan.',
    next_step: 'Look at the plan again.',
  };
  showOne({ ...plan, lines: [] }, { [`POST ${REMOVAL}/decide`]: [409, refusal] });
  await screen.findByRole('grid', { name: 'What is affected' });
  fill(/^Reason/, 'It was withdrawn.');
  press('Begin the removal');
  expect(await screen.findByText(refusal.detail)).toBeTruthy();
});

it('accepts the risk for everything, with a last day and a reason', async () => {
  const { sent } = showOne(plan, {
    [`POST ${REMOVAL}/accept-risk`]: [200, removal('accepted')],
  });
  await screen.findByRole('grid', { name: 'What is affected' });
  press('Accept the risk instead');
  const dialog = within(screen.getByRole('dialog', { name: 'Accept the risk' }));
  const day = soon();
  fireEvent.change(dialog.getByLabelText(/^Last day/), { target: { value: day } });
  fireEvent.change(dialog.getByLabelText(/^Reason/), { target: { value: 'The contract ends.' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Accept the risk' }));
  await waitFor(() =>
    expect(sent()).toEqual([
      [`POST /${ID}/accept-risk`, { until: endOfDay(day), reason: 'The contract ends.' }],
    ]),
  );
});

it('lets only somebody who may approve decide', async () => {
  showOne(plan, {}, builder);
  await screen.findByRole('grid', { name: 'What is affected' });
  expect(button('Begin the removal').getAttribute('aria-disabled')).toBe('true');
  expect(screen.getAllByText(/Only somebody who may approve/).length).toBeGreaterThan(0);
});

const working = removal('working', {
  about: {
    waits_for: 'Still there: “Claims”, version 1.',
    next_step: 'Look at the list, and try again.',
  },
  items: [
    item(
      'dataset',
      '“Claims”, version 1',
      { count: 3, total: 40 },
      { outcome: 'left', detail: 'A model uses it.', left: ['Its rows are still there.'] },
    ),
  ],
  lines: [line(CLAIMS, 'Claims', { choice: 'replace', refresh_id: 'r1' })],
  has_rest: true,
  screen_path: `/monitoring/lines/${CLAIMS}/refresh`,
});

it('says what is left while it works, and what a person can do', async () => {
  const { sent } = showOne(working, {
    [`POST ${REMOVAL}/try-again`]: [200, working],
    [`POST ${REMOVAL}/end-with-rest`]: [200, removal('done')],
  });
  expect(await screen.findByText('Still there: “Claims”, version 1.')).toBeTruthy();
  expect(screen.getByText('Not deleted completely')).toBeTruthy();
  expect(screen.getByText('Its rows are still there.')).toBeTruthy();
  const place = screen.getByRole('link', { name: 'Open the place' });
  expect(place.getAttribute('href')).toBe(`/monitoring/lines/${CLAIMS}/refresh`);
  expect(screen.queryByRole('button', { name: 'Cancel the removal' })).toBeNull();
  press('Try again now');
  await waitFor(() => expect(sent()).toEqual([[`POST /${ID}/try-again`, null]]));
  press('End it with a reason');
  press('End the removal');
  expect((await screen.findAllByText('Write a reason.')).length).toBeGreaterThan(0);
  fill(/^Reason/, 'Our admin deletes it by hand.');
  press('End the removal');
  await waitFor(() =>
    expect(sent()[1]).toEqual([
      `POST /${ID}/end-with-rest`,
      { reason: 'Our admin deletes it by hand.' },
    ]),
  );
});

it('chooses another way for a model line while it works', async () => {
  const { sent } = showOne(working, {
    [`POST ${REMOVAL}/lines/${CLAIMS}`]: [200, working],
  });
  await screen.findByText('Still there: “Claims”, version 1.');
  press('Choose another way');
  fireEvent.click(screen.getByRole('radio', { name: /Delete the versions now/ }));
  fill(/^Reason/, 'We cannot wait for the training.');
  press('Do it this way');
  await waitFor(() =>
    expect(sent()).toEqual([
      [
        `POST /${ID}/lines/${CLAIMS}`,
        { choice: 'take_out', until: null, reason: 'We cannot wait for the training.' },
      ],
    ]),
  );
});

it('cancels before anything is deleted', async () => {
  const { sent } = showOne(plan, { [`POST ${REMOVAL}/cancel`]: [200, removal('cancelled')] });
  await screen.findByRole('grid', { name: 'What is affected' });
  press('Cancel the removal');
  const dialog = within(screen.getByRole('dialog', { name: 'Cancel the removal' }));
  fireEvent.click(dialog.getByRole('button', { name: 'Cancel the removal' }));
  await waitFor(() => expect(sent()).toEqual([[`POST /${ID}/cancel`, { reason: '' }]]));
});

it('shows what stays, until when, and that the last search found nothing', async () => {
  const done = removal('done', {
    about: { ended_at: '2026-12-04T09:00:00Z' },
    items: [item('document', 'Letter.pdf', {}, { outcome: 'deleted', at: SEARCHED })],
    report: {
      searched_at: SEARCHED,
      is_clean: true,
      deleted: 1,
      stays: [
        { what: 'Backups', why: 'They are kept.', until: '2027-01-04T09:00:00Z', since: null },
        { what: 'An exported copy of Claims, v1', why: 'Ask.', until: null, since: SEARCHED },
      ],
    },
  });
  const page = '<!doctype html><title>Removal</title>';
  showOne(done, { [`GET ${REMOVAL}/report`]: [200, page] });
  const table = await screen.findByRole('grid', { name: 'What stays' });
  expect(screen.getByText('The last search found nothing more')).toBeTruthy();
  expect(within(table).getByText(/2027/)).toBeTruthy();
  expect(within(table).getByText('No known day')).toBeTruthy();
  expect(button('Save the report')).toBeTruthy();
  expect(screen.queryByText('Decide')).toBeNull();
});
