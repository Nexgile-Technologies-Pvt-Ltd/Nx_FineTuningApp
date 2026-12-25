import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { TemplatesScreen } from './copies/TemplatesScreen';
import { likeness } from './copies/words';
import { CurationScreen } from './CurationScreen';
import { API, AT, ID, PROJECT, playEngine, query, show } from './testing';

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const URL = `${API}/duplicates`;
const KEPT = '01900000-0000-7000-8000-000000000021';
const COPY = '01900000-0000-7000-8000-000000000022';
const OTHER = '01900000-0000-7000-8000-000000000023';
const STEP = '01900000-0000-7000-8000-000000000031';
const tab = new URLSearchParams({ project: PROJECT, tab: 'duplicates' });

const overview = {
  limits: { near: 0.8, meaning: 0.85, use_meaning: true, across_languages: false },
  report: {
    finished_at: AT,
    documents: 40,
    held: 2,
    not_readable: 1,
    same_text: 1,
    near: 1,
    meaning: null,
    meaning_skipped: 'No embedding model is set up.',
    meaning_next_step: 'Connect a model server on this computer.',
    seconds: {},
    outdated: true,
  },
  groups: 1,
  suggested: 1,
  look: 1,
  removed: 0,
  state: 'state-1',
  near_effects: [
    { limit: 0.8, groups: 1, copies: 2 },
    { limit: 0.9, groups: 1, copies: 1 },
  ],
  meaning_effects: [],
  ignored_template_parts: 0,
  run: null,
};

const document = {
  document_id: KEPT,
  name: 'SAMPLE rule.docx',
  path: 'rules/SAMPLE rule.docx',
  source_name: 'Sample folder',
  modified_at: AT,
  state: 'keep',
  look_because: null,
  look_text: null,
  same_text: true,
  overlap: null,
  meaning: null,
};
const group = {
  id: ID,
  number: 7,
  kept_document_id: KEPT,
  kept_because: 'newest',
  kept_text: 'It is the newest',
  documents: [
    document,
    { ...document, document_id: COPY, name: 'SAMPLE rule (1).docx', state: 'suggested' },
    {
      ...document,
      document_id: OTHER,
      name: 'SAMPLE old rule.docx',
      state: 'look',
      look_because: 'numbers',
      look_text: 'A number is different',
      same_text: false,
      overlap: 0.996,
    },
  ],
  document_count: 3,
  suggested: 1,
  look: 1,
  removed: 0,
  weakest: {
    one_id: COPY,
    one_name: 'SAMPLE rule (1).docx',
    two_id: OTHER,
    two_name: 'SAMPLE old rule.docx',
    likeness: 0.91,
    scale: 'text',
  },
};

const engine = {
  [`GET ${URL}`]: overview,
  [`GET ${URL}/lost`]: [],
  [`GET ${URL}/steps`]: [],
  [`GET ${URL}/groups`]: { items: [group], next_cursor: null },
  [`GET ${URL}/groups/${ID}`]: group,
  [`GET ${URL}/difference`]: {
    one_id: KEPT,
    two_id: OTHER,
    segments: [
      { side: 'both', text: 'The limit is ', matters: false },
      { side: 'one', text: '500', matters: true },
      { side: 'two', text: '5,000', matters: true },
      { side: 'both', text: ' euros.', matters: false },
    ],
    cut_short: false,
  },
  [`POST ${URL}/removals`]: { documents: 1, step_id: STEP },
  [`POST ${URL}/undo`]: { documents: 1, step_id: STEP },
  [`POST ${URL}/keep`]: null,
  [`PUT ${URL}/limits`]: { ...overview.limits, near: 0.9 },
};

function bodyOf(sent: { call: string; body: unknown }[], call: string) {
  return sent.find((row) => row.call === call)?.body;
}

describe('duplicates', () => {
  it('starts with an empty state and removes nothing by itself', async () => {
    const sent = playEngine({
      ...engine,
      [`GET ${URL}`]: { ...overview, report: null, groups: 0, suggested: 0, look: 0 },
    });
    show(<CurationScreen params={{}} query={tab} />);
    await screen.findByText('Nobody has looked for duplicates yet');
    expect(screen.queryByRole('button', { name: /Remove/ })).toBeNull();
    expect(sent.every((row) => row.call.startsWith('GET'))).toBe(true);
  });

  it('says that the third step was skipped, and why', async () => {
    playEngine(engine);
    show(<CurationScreen params={{}} query={tab} />);
    await screen.findByText('The meaning was skipped. No embedding model is set up.');
    screen.getByText(/Connect a model server on this computer/);
    screen.getByText('These groups are from before a change.');
    screen.getByText('3 documents were left out.');
  });

  it('removes only after a confirmation, and sends what was shown', async () => {
    const sent = playEngine(engine);
    show(<CurationScreen params={{}} query={tab} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Remove 1 copy' }));
    const dialog = screen.getByRole('alertdialog');
    within(dialog).getByText(/1 document that a person has to compare first will stay/);
    expect(bodyOf(sent, `POST ${URL}/removals`)).toBeUndefined();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove' }));
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/removals`)).toEqual({
        project_id: PROJECT,
        state: 'state-1',
      }),
    );
  });

  it('says for each limit what it would find', async () => {
    const sent = playEngine(engine);
    show(<CurationScreen params={{}} query={tab} />);
    const field = await screen.findByLabelText('Near copies from');
    within(field).getByRole('option', { name: '0.80: 1 group, 2 copies' });
    fireEvent.change(field, { target: { value: '0.9' } });
    fireEvent.click(screen.getByRole('button', { name: 'Use these limits' }));
    await waitFor(() =>
      expect(bodyOf(sent, `PUT ${URL}/limits`)).toEqual({
        project_id: PROJECT,
        limits: { ...overview.limits, near: 0.9 },
      }),
    );
  });

  it('shows a group with its weakest link and marks a different number', async () => {
    const sent = playEngine({ ...engine, [`POST ${URL}/groups/${ID}/removals`]: { documents: 1 } });
    show(<CurationScreen params={{}} query={tab} />);
    fireEvent.click(await screen.findByText('It is the newest'));
    const panel = await screen.findByRole('dialog', { name: 'Group 7' });
    await within(panel).findByText('Weakest link: 0.91 in word groups');
    within(panel).getByText('Compare: A number is different');

    // Only what the app suggests is chosen.
    const chosen = within(panel).getAllByRole<HTMLInputElement>('checkbox');
    expect(chosen.map((box) => box.checked)).toEqual([true, false]);

    fireEvent.click(within(panel).getAllByRole('button', { name: 'Compare' })[1] as HTMLElement);
    await within(panel).findByText('A number or a “not” is different.');
    within(panel).getByText('“500” (stays), “5,000” (other)');
    expect(within(panel).getByText('5,000').tagName).toBe('INS');

    fireEvent.click(within(panel).getByRole('button', { name: 'Remove 1 document' }));
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/groups/${ID}/removals`)).toEqual({
        kept_document_id: KEPT,
        document_ids: [COPY],
      }),
    );
  });

  it('undoes a step, and offers another document when the kept one is gone', async () => {
    const sent = playEngine({
      ...engine,
      [`GET ${URL}/steps`]: [{ id: STEP, created_at: AT, documents: 3, removed: 2 }],
      [`GET ${URL}/lost`]: [
        {
          kept_document_id: KEPT,
          removed_documents: 2,
          suggested_id: COPY,
          suggested_name: 'SAMPLE rule (1).docx',
        },
      ],
    });
    show(<CurationScreen params={{}} query={tab} />);
    await screen.findByText(/3 copies removed, 1 back/);
    fireEvent.click(screen.getByRole('button', { name: /^Undo / }));
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/undo`)).toEqual({ project_id: PROJECT, step_id: STEP }),
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Keep “SAMPLE rule (1).docx”' }));
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/keep`)).toEqual({ project_id: PROJECT, document_id: COPY }),
    );
  });

  it('cuts a likeness, so that only equal texts get a 1', () => {
    expect([1, 0.9999, 0.8].map(likeness)).toEqual(['1.00', '0.99', '0.80']);
  });
});

describe('template parts', () => {
  it('saves what to leave out', async () => {
    const part = { id: ID, text: 'SAMPLE terms for everybody', documents: 12, ignored: false };
    const sent = playEngine({
      [`GET ${URL}/template-parts`]: [part],
      [`PUT ${URL}/template-parts`]: [{ ...part, ignored: true }],
    });
    show(<TemplatesScreen params={{}} query={query} />);
    fireEvent.click(await screen.findByLabelText('SAMPLE terms for everybody'));
    fireEvent.change(screen.getByLabelText(/More text/), { target: { value: 'One line' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved. Look for duplicates again to use it.');
    expect(bodyOf(sent, `PUT ${URL}/template-parts`)).toEqual({
      project_id: PROJECT,
      ignored_ids: [ID],
      add_text: 'One line',
    });
  });
});
