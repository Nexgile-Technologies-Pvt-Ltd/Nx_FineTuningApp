import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { CurationScreen } from './CurationScreen';
import { DocumentScreen } from './privacy/DocumentScreen';
import { MarkScreen } from './privacy/MarkScreen';
import { OriginalsScreen } from './privacy/OriginalsScreen';
import { markedText, markFrom, marksOfValue, pieces, withMark } from './privacy/marks';
import { RulesScreen } from './privacy/RulesScreen';
import { SampleScreen } from './privacy/SampleScreen';
import { API, AT, ID, PROJECT, playEngine, query, sayJobChanged, show } from './testing';

/** Everything in this file is made up. */
afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const summary = {
  checked: 3,
  outdated: 0,
  nothing_found: 1,
  redacted: 1,
  held: 1,
  released: 0,
  by_type: [{ type: 'email', title: 'Email addresses', values: 4, documents: 2 }],
  unchecked_languages: [],
  run: null,
};

const held = {
  document_id: ID,
  name: 'SAMPLE letter.pdf',
  folder: '',
  document_version: 1,
  status: 'held',
  kept_out_by_a_person: false,
  hold_reasons: ['email'],
  hold_reason_titles: ['Email addresses'],
  counts: [{ type: 'email', title: 'Email addresses', values: 1, documents: 1 }],
  languages: [{ code: 'en', title: 'English' }],
  unchecked_languages: [],
  outdated: false,
  checked_at: AT,
  original_deleted: false,
};

function recall(marked: number, found: number) {
  return {
    type: 'person',
    title: 'Names of people',
    language: null,
    marked,
    found,
    found_as_other_type: 0,
    recall: marked ? found / marked : null,
    recall_low: marked ? 0.5 : null,
    recall_high: marked ? 0.9 : null,
    false_hits: 0,
    samples: 1,
  };
}

const measured = {
  id: ID,
  created_at: '2026-12-25T10:00:00Z',
  outdated: false,
  samples: 1,
  marks: 10,
  results: [recall(10, 8), { ...recall(0, 0), type: 'phone', title: 'Phone numbers' }],
  comparisons: [],
};

describe('the overview', () => {
  it('asks for a project first', () => {
    show(<CurationScreen params={{}} query={new URLSearchParams()} />);
    screen.getByText('No project is open');
  });

  it('says that nothing was checked, and starts the check', async () => {
    const run = {
      id: ID,
      project_id: PROJECT,
      kind: 'privacy',
      state: 'running',
      done: 5,
      total: 20,
      result: {},
      error: null,
      error_next_step: null,
      created_at: AT,
      finished_at: null,
    };
    const sent = playEngine({
      [`GET ${API}/privacy/summary`]: { ...summary, checked: 0, held: 0, by_type: [] },
      [`GET ${API}/privacy/measurements/latest`]: null,
      [`POST ${API}/privacy/checks`]: run,
      [`GET ${API}/runs/${ID}`]: run,
    });
    show(<CurationScreen params={{}} query={query} />);
    await screen.findByText('No document was checked yet');
    fireEvent.click(screen.getByRole('button', { name: 'Check all documents' }));
    await screen.findByText('5 of 20 documents');
    screen.getByRole('button', { name: 'Stop' });
    expect(sent).toContainEqual({
      call: `POST ${API}/privacy/checks`,
      body: { project_id: PROJECT },
    });
  });

  it('follows the check through a wait and a pause to its end', async () => {
    let run: Record<string, unknown> = {
      id: ID,
      project_id: PROJECT,
      kind: 'privacy',
      state: 'queued',
      done: 0,
      total: 0,
      result: {},
      error: null,
      error_next_step: null,
      created_at: AT,
      finished_at: null,
    };
    let checked = 0;
    const sent = playEngine({
      [`GET ${API}/privacy/summary`]: () => ({ ...summary, checked, by_type: [], run }),
      [`GET ${API}/privacy/measurements/latest`]: null,
      [`GET ${API}/privacy/documents`]: { items: [], next_cursor: null },
      [`GET ${API}/runs/${ID}`]: () => run,
      [`POST /api/v1/core/jobs/${ID}/resume`]: {},
    });
    const change = (values: object) => {
      run = { ...run, ...values };
      sayJobChanged(ID);
    };
    show(<CurationScreen params={{}} query={query} />);
    await screen.findByText('Waits for other work to finish');
    change({ state: 'paused', done: 4, total: 10 });
    await screen.findByText('Looking for personal data and secrets: paused');
    screen.getByText('4 of 10 documents');
    fireEvent.click(screen.getByRole('button', { name: 'Go on' }));
    await waitFor(() => expect(sent.at(-1)?.call).toBe(`POST /api/v1/core/jobs/${ID}/resume`));
    change({ state: 'running', done: 5 });
    await screen.findByText('5 of 10 documents');
    expect(screen.queryByRole('button', { name: 'Go on' })).toBeNull();
    checked = 10;
    change({ state: 'succeeded', done: 10 });
    await waitFor(() => expect(screen.queryByText(/of 10 documents/)).toBeNull());
    await waitFor(() => expect(screen.queryByText('No document was checked yet')).toBeNull());
  });

  it('shows why a check failed, with the next step', async () => {
    playEngine({
      [`GET ${API}/privacy/summary`]: {
        ...summary,
        run: {
          id: ID,
          project_id: PROJECT,
          kind: 'privacy',
          state: 'failed',
          done: 1,
          total: 3,
          result: {},
          error: 'The app was closed before this work was finished.',
          error_next_step: 'Start it again.',
          created_at: AT,
          finished_at: AT,
        },
      },
      [`GET ${API}/privacy/measurements/latest`]: null,
      [`GET ${API}/privacy/documents`]: { items: [held], next_cursor: null },
    });
    show(<CurationScreen params={{}} query={query} />);
    await screen.findByText('The app was closed before this work was finished.');
    screen.getByText('Start it again.');
  });

  it('never promises that everything is found', async () => {
    playEngine({
      [`GET ${API}/privacy/summary`]: {
        ...summary,
        unchecked_languages: [{ code: 'ja', title: 'Japanese', documents: 2 }],
      },
      [`GET ${API}/privacy/measurements/latest`]: measured,
      [`GET ${API}/privacy/documents`]: { items: [held], next_cursor: null },
    });
    show(<CurationScreen params={{}} query={query} />);
    await screen.findByText('In your sample, the rules found 8 of 10 values (80%).');
    screen.getByText(/No tool finds all personal data/);
    screen.getByText('Not fully checked: Japanese (2 documents)');
    await screen.findByText('SAMPLE letter.pdf');
  });
});

describe('a document on hold', () => {
  it('shows the finds in words, and is released with the reasons that were seen', async () => {
    const sent = playEngine({
      [`GET ${API}/privacy/documents/${ID}`]: {
        document: held,
        segments: [
          { text: 'Write to ', type: null, title: null, replacement: null },
          {
            text: 'mara@example.com',
            type: 'email',
            title: 'Email addresses',
            replacement: '[EMAIL]',
          },
        ],
        next_start: null,
      },
      [`POST ${API}/privacy/documents/${ID}/release`]: { ...held, status: 'released' },
    });
    show(<DocumentScreen params={{ id: ID }} query={query} />);
    const value = await screen.findByText('mara@example.com');
    expect(value.textContent).toContain('Email addresses');
    fireEvent.click(screen.getByLabelText('What later steps see'));
    screen.getByText('[EMAIL]');
    expect(screen.queryByText('mara@example.com')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Release the document' }));
    const dialog = await screen.findByRole('alertdialog', { hidden: true });
    within(dialog).getByText(/A value that the rules missed goes on as well/);
    fireEvent.click(
      within(dialog).getByRole('button', { name: 'Release the document', hidden: true }),
    );
    await waitFor(() =>
      expect(sent).toContainEqual({
        call: `POST ${API}/privacy/documents/${ID}/release`,
        body: { hold_reasons: ['email'] },
      }),
    );
  });
});

describe('originals', () => {
  it('says what is lost, and deletes only after the word was typed', async () => {
    const run = {
      id: ID,
      project_id: PROJECT,
      kind: 'originals',
      state: 'running',
      done: 1,
      total: 3,
      result: {},
      error: null,
      error_next_step: null,
      created_at: AT,
      finished_at: null,
    };
    const sent = playEngine({
      [`GET ${API}/privacy/originals`]: { kept: 5, finished: 3, deleted: 0, run: null },
      [`POST ${API}/privacy/originals/deletions`]: run,
      [`GET ${API}/runs/${ID}`]: run,
    });
    show(<OriginalsScreen params={{}} query={query} />);
    fireEvent.click(await screen.findByRole('button', { name: /not needed/ }));
    const dialog = await screen.findByRole('alertdialog', { hidden: true });
    within(dialog).getByText('Delete 3 originals for good?');
    within(dialog).getByText(/You can never cut these documents again/);
    const confirm = within(dialog).getByRole('button', { name: /Delete them/, hidden: true });
    fireEvent.click(confirm);
    expect(sent.map((one) => one.call)).toEqual([`GET ${API}/privacy/originals`]);
    fireEvent.change(within(dialog).getByRole('textbox', { hidden: true }), {
      target: { value: 'delete' },
    });
    fireEvent.click(confirm);
    await screen.findByText('1 of 3 documents');
    expect(sent).toContainEqual({
      call: `POST ${API}/privacy/originals/deletions`,
      body: { project_id: PROJECT },
    });
  });

  it('shows a document without its original', async () => {
    playEngine({
      [`GET ${API}/privacy/documents/${ID}`]: {
        document: { ...held, status: 'redacted', hold_reasons: [], original_deleted: true },
        segments: [],
        next_start: null,
      },
    });
    show(<DocumentScreen params={{ id: ID }} query={query} />);
    await screen.findByText('You deleted the original of this document.');
    expect(screen.queryByRole('button', { name: 'Delete the original' })).toBeNull();
  });
});

const rules = {
  number: 2,
  version: 'abc',
  rules: {
    actions: { 'custom:project': 'hold' },
    default_action: 'label',
    patterns: [],
    word_lists: [{ name: 'project', words: ['Nordwind'], type: '' }],
    exceptions: [],
    unsupported_language: 'hold',
  },
  types: [
    {
      type: 'person',
      title: 'Names of people',
      action: 'label',
      built_in: true,
      needs_language: true,
    },
    {
      type: 'custom:project',
      title: 'project',
      action: 'hold',
      built_in: false,
      needs_language: false,
    },
  ],
  supported_languages: [{ code: 'en', title: 'English' }],
  coverage: [{ place: 'Faces', covered: false, note: 'Pictures are not checked.' }],
};

describe('the rules', () => {
  it('saves a change on top of the version that was shown', async () => {
    const sent = playEngine({
      [`GET ${API}/privacy/rules`]: rules,
      [`PUT ${API}/privacy/rules`]: { ...rules, number: 3 },
    });
    show(<RulesScreen params={{}} query={query} />);
    fireEvent.change(await screen.findByLabelText('Names of people'), {
      target: { value: 'stand_in' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Remove project' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add an exception' }));
    fireEvent.change(screen.getByLabelText('Word or value'), { target: { value: ' Mercedes ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save the rules' }));
    await screen.findByText('The rules are saved.');
    expect(sent.find((it) => it.call.startsWith('PUT'))?.body).toEqual({
      project_id: PROJECT,
      based_on: 2,
      rules: {
        // The action of the removed list is gone, because the engine would refuse it.
        actions: { person: 'stand_in' },
        default_action: 'label',
        patterns: [],
        word_lists: [],
        exceptions: [{ text: 'Mercedes', type: null }],
        unsupported_language: 'hold',
      },
    });
  });

  it('names what is not covered', async () => {
    playEngine({ [`GET ${API}/privacy/rules`]: rules });
    show(<RulesScreen params={{}} query={query} />);
    await screen.findByText('Not covered');
    screen.getByText(/Pictures are not checked/);
  });
});

const sample = {
  id: ID,
  project_id: PROJECT,
  document_id: ID,
  document_name: 'SAMPLE letter.pdf',
  language: { code: 'en', title: 'English' },
  mark_count: 0,
  finished_at: null,
  created_at: AT,
};

describe('the sample check', () => {
  it('says "not measured" for a type without a mark', async () => {
    playEngine({
      [`GET ${API}/privacy/samples`]: {
        items: [{ ...sample, finished_at: AT }],
        next_cursor: null,
      },
      [`GET ${API}/privacy/measurements/latest`]: measured,
    });
    show(<SampleScreen params={{}} query={query} />);
    const table = await screen.findByRole('grid', {
      name: 'Share of the marked values that the rules found',
    });
    within(table).getByText('8 of 10 (80%)');
    within(table).getByText('50% and 90%');
    const phone = within(table).getByText('Phone numbers').closest('[role="row"]');
    expect(phone?.textContent).toContain('not measured');
  });

  it('marks a value everywhere with the keyboard, and sends character positions', async () => {
    const text = 'Dear 😀 Mara, Mara wrote. Maras too.';
    const sent = playEngine({
      [`GET ${API}/privacy/samples/${ID}`]: { sample, text, marks: [] },
      [`GET ${API}/privacy/rules`]: rules,
      [`GET ${API}/privacy/measurements/latest`]: measured,
      [`PUT ${API}/privacy/samples/${ID}/marks`]: sample,
    });
    show(<MarkScreen params={{ id: ID }} query={query} />);
    const field = await screen.findByLabelText('Or type a value, to mark it everywhere');
    fireEvent.change(field, { target: { value: 'Lena' } });
    fireEvent.submit(field);
    await screen.findByText('“Lena” does not stand in the text like this.');
    fireEvent.change(field, { target: { value: 'Mara' } });
    fireEvent.submit(field);
    await screen.findByText('Marks (2)');
    // An open sample must not show what the rules found.
    expect(screen.queryByText(/The rules/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Every value is marked' }));
    await waitFor(() =>
      expect(sent.at(-1)).toEqual({
        call: `PUT ${API}/privacy/samples/${ID}/marks`,
        body: {
          marks: [
            { start: 7, end: 11, type: 'person' },
            { start: 13, end: 17, type: 'person' },
          ],
          finished: true,
        },
      }),
    );
  });
});

describe('positions of marks', () => {
  const text = 'Hi 😀 Mara Beispiel!';

  it('counts an emoji as one character', () => {
    const at = text.indexOf('Mara');
    const mark = markFrom(text, at - 1, at + 'Mara Beispiel'.length, 'person');
    expect(mark).toEqual({ start: 5, end: 18, type: 'person' });
    expect(mark && markedText(text, mark)).toBe('Mara Beispiel');
    expect(markFrom(text, 2, 3, 'person')).toBeNull();
  });

  it('lets a new mark take the place of those it touches', () => {
    const [first] = marksOfValue(text, 'Mara', 'person');
    const [whole] = marksOfValue(text, 'Mara Beispiel', 'person');
    expect(first && whole && withMark([first], whole)).toEqual([whole]);
  });

  it('draws the text without losing a character', () => {
    const marks = marksOfValue(text, 'Beispiel', 'person');
    const parts = pieces(text, marks);
    expect(parts.map((part) => part.text).join('')).toBe(text);
    expect(parts.filter((part) => part.mark)).toHaveLength(1);
  });
});
