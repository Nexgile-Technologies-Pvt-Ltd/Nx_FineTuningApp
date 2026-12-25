import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { CheckScreen } from './categories/CheckScreen';
import { ListScreen, toList } from './categories/ListScreen';
import { CurationScreen } from './CurationScreen';
import { API, AT, ID, PROJECT, playEngine, query, show } from './testing';

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const TRAVEL = '01900000-0000-7000-8000-000000000011';
const LEASES = '01900000-0000-7000-8000-000000000012';
const tab = new URLSearchParams({ project: PROJECT, tab: 'categories' });
const unknown = { right: 0, total: 0, share: null, low: null, high: null };
const quality = {
  labelled: 0,
  without_answer: 0,
  all: unknown,
  above_limit: unknown,
  categories: [],
};

const overview = {
  categories: [
    { id: TRAVEL, name: 'Travel', description: 'Trips for work', documents: 19 },
    { id: LEASES, name: 'Leases', description: '', documents: 0 },
  ],
  folder_rules: [{ folder: 'Finance', category_id: TRAVEL }],
  settings: { model_id: 'sample-model', limit: 0.7 },
  assigned: 19,
  review: [{ reason: 'low_confidence', title: 'The app is not sure', documents: 1 }],
  decided_by: { model: 19 },
  hints: [
    { kind: 'nearly_all', category_id: TRAVEL, documents: 19, share: 1 },
    { kind: 'empty', category_id: LEASES, documents: 0, share: 0 },
  ],
  run: null,
  suggestion_run: null,
};

const waiting = {
  document_id: ID,
  document_name: 'SAMPLE claim.pdf',
  folder: 'Finance',
  status: 'review',
  category_id: null,
  category_name: null,
  decided_by: null,
  review_reason: 'low_confidence',
  review_reason_title: 'The app is not sure',
  first: { category_id: TRAVEL, name: 'Travel', confidence: 0.5 },
  second: { category_id: LEASES, name: 'Leases', confidence: 0.4 },
  reason: 'It names a hotel.',
  model_id: 'sample-model',
  updated_at: AT,
};

const engine = {
  [`GET ${API}/categories`]: overview,
  [`GET ${API}/labels/quality`]: quality,
  [`GET ${API}/assignments`]: { items: [waiting], next_cursor: null },
  [`GET ${API}/assignments/${ID}`]: { assignment: waiting, evidence: 'The hotel cost 90 euros.' },
  [`GET ${API}/documents/${ID}/preview`]: {
    document_id: ID,
    name: 'SAMPLE claim.pdf',
    text: 'A claim for a trip.',
    is_whole: true,
  },
  [`POST ${API}/assignments`]: { documents: 1 },
  [`GET ${API}/categories/suggestions`]: {
    from_folders: [
      { name: 'travel', description: '' },
      { name: 'Kitchen', description: '' },
    ],
    from_model: [],
  },
  [`GET ${API}/classification/models`]: [
    { id: 'sample-model', name: 'SAMPLE model', allowed: true, reason: '', next_step: '' },
    { id: 'other', name: 'SAMPLE other', allowed: false, reason: 'Not allowed.', next_step: '' },
  ],
};

describe('the categories tab', () => {
  it('explains the first step when there is no category', async () => {
    playEngine({
      ...engine,
      [`GET ${API}/categories`]: { ...overview, categories: [], hints: [], folder_rules: [] },
    });
    show(<CurationScreen params={{}} query={tab} />);
    await screen.findByText('There are no categories yet');
    screen.getByRole('link', { name: 'Categories and rules' });
  });

  it('points out an empty category, one with nearly all, and a missing measurement', async () => {
    playEngine(engine);
    show(<CurationScreen params={{}} query={tab} />);
    await screen.findByText('“Travel” holds 100% of all sorted documents.');
    screen.getByText('1 category has no documents: Leases.');
    screen.getByText('How often the model is right: not measured.');
    screen.getByText('1, not used for training');
  });

  it('shows both choices of a document that waits, and puts it into a category', async () => {
    const sent = playEngine(engine);
    show(<CurationScreen params={{}} query={tab} />);
    fireEvent.click(await screen.findByText('SAMPLE claim.pdf'));
    const panel = await screen.findByRole('dialog', { name: 'SAMPLE claim.pdf' });
    await within(panel).findByText('The hotel cost 90 euros.');
    within(panel).getByText('Travel (50%)');
    within(panel).getByText('Leases (40%)');
    within(panel).getByText('It names a hotel.');
    await within(panel).findByText('A claim for a trip.');
    fireEvent.change(within(panel).getByLabelText('Category'), { target: { value: LEASES } });
    fireEvent.click(within(panel).getByRole('button', { name: 'Put here' }));
    await waitFor(() =>
      expect(sent).toContainEqual({
        call: `POST ${API}/assignments`,
        body: { project_id: PROJECT, document_ids: [ID], category_id: LEASES },
      }),
    );
  });

  it('puts several documents into a category at once', async () => {
    const sent = playEngine(engine);
    show(<CurationScreen params={{}} query={tab} />);
    await screen.findByText('SAMPLE claim.pdf');
    fireEvent.click(screen.getAllByRole('checkbox').at(-1) as HTMLElement);
    screen.getByText('1 row selected');
    fireEvent.click(screen.getByRole('button', { name: 'Put here' }));
    await waitFor(() =>
      expect(sent.find((it) => it.call === `POST ${API}/assignments`)?.body).toEqual({
        project_id: PROJECT,
        document_ids: [ID],
        category_id: TRAVEL,
      }),
    );
  });
});

describe('the category list', () => {
  it('reads a typed list', () => {
    expect(toList('A: first\n\n B \nhttp://x')).toEqual([
      { name: 'A', description: 'first' },
      { name: 'B', description: '' },
      { name: 'http://x', description: '' },
    ]);
  });

  it('offers only folders that are not categories yet, and models that are allowed', async () => {
    const sent = playEngine({ ...engine, [`POST ${API}/categories`]: [] });
    show(<ListScreen params={{}} query={query} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add 1 category' }));
    await waitFor(() =>
      expect(sent).toContainEqual({
        call: `POST ${API}/categories`,
        body: { project_id: PROJECT, categories: [{ name: 'Kitchen', description: '' }] },
      }),
    );
    const names = within(screen.getByLabelText('Model')).getAllByRole('option');
    expect(names.map((option) => option.textContent)).toEqual([
      'No model: only you and the folder rules',
      'SAMPLE model',
    ]);
    screen.getByText('1 model is not allowed for this');
  });

  it('says what a removal does before it happens', async () => {
    const sent = playEngine({ ...engine, [`DELETE ${API}/categories/${TRAVEL}`]: null });
    show(<ListScreen params={{}} query={query} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Change Travel' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Remove' }));
    const dialog = await screen.findByRole('alertdialog', { name: 'Remove “Travel”?' });
    within(dialog).getByText(/19 documents go back to the list of those that wait/);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove the category' }));
    await waitFor(() =>
      expect(sent.map((it) => it.call)).toContain(`DELETE ${API}/categories/${TRAVEL}`),
    );
  });
});

describe('the check', () => {
  const label = {
    id: ID,
    document_id: ID,
    document_name: 'SAMPLE claim.pdf',
    category_id: null,
    labelled_at: null,
  };

  it('lets a person sort without the answer of the app', async () => {
    const sent = playEngine({
      ...engine,
      [`GET ${API}/labels`]: { items: [label], next_cursor: null },
      [`PUT ${API}/labels/${ID}`]: { ...label, category_id: TRAVEL, labelled_at: AT },
    });
    show(<CheckScreen params={{}} query={query} />);
    await screen.findByText('A claim for a trip.');
    expect(sent.map((it) => it.call)).not.toContain(`GET ${API}/assignments/${ID}`);
    fireEvent.change(screen.getByLabelText('It belongs to'), { target: { value: TRAVEL } });
    fireEvent.click(screen.getByRole('button', { name: 'Save and show the next one' }));
    await waitFor(() =>
      expect(sent).toContainEqual({
        call: `PUT ${API}/labels/${ID}`,
        body: { category_id: TRAVEL },
      }),
    );
  });

  it('shows how often the app was right for each category, with the counts', async () => {
    const rate = { right: 8, total: 10, share: 0.8, low: 0.49, high: 0.94 };
    playEngine({
      ...engine,
      [`GET ${API}/labels`]: { items: [], next_cursor: null },
      [`GET ${API}/labels/quality`]: {
        labelled: 10,
        without_answer: 0,
        all: rate,
        above_limit: { right: 7, total: 7, share: 1, low: 0.65, high: 1 },
        categories: [
          { category_id: TRAVEL, name: 'Travel', belongs_here: rate, app_said_so: unknown },
        ],
      },
    });
    show(<CheckScreen params={{}} query={query} />);
    await screen.findByText(
      'The app and you agree on 8 of 10 (80%). The true share lies likely between 49% and 94%.',
    );
    screen.getByText(/7 of 7 \(100%\) are right/);
    screen.getByText('not measured');
  });
});
