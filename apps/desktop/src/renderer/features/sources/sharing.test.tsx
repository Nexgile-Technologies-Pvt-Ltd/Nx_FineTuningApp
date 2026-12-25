import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ConnectForm } from './ConnectForm';
import { NarrowedScreen } from './NarrowedScreen';
import { MissingAudience, NarrowedNotice, SharingCard } from './SharingCard';
import type { SourceSharing } from './sharing';
import { list, play } from './testing';
import { WhoMaySee } from './WhoMaySee';

const PROJECT = '01900000-0000-7000-8000-0000000000aa';
const AT = '2026-03-02T08:00:00Z';

const grantee = (name: string, more = {}) => ({
  id: name,
  kind: 'group' as const,
  name,
  mail: null,
  login: null,
  member_count: null,
  is_gone: false,
  ...more,
});
const grant = (name: string, more = {}, origin = 'document', through = '') => ({
  grantee: grantee(name, more),
  origin: origin as 'document',
  through,
});
const site = {
  grants: [
    grant('Claims handlers', { member_count: 12 }, 'above', 'Claims'),
    grant('Ana Novak', { kind: 'person', mail: 'ana@company.example', is_gone: true }),
    grant('Everybody, also without signing in', { kind: 'anyone' }, 'link'),
  ],
  count: 140,
};

const silent: SourceSharing = {
  source_tells: false,
  needs_an_answer: true,
  audience: 'not_said',
  people: [],
  groups: [],
  known: 0,
  by_hand: 0,
  unknown: 12,
  reasons: [{ message: 'Nobody has said it.', count: 12 }],
  lists: [],
  list_count: 0,
  open_matches: 0,
  narrowed: 0,
  checked_at: null,
  problem: null,
};
const telling: SourceSharing = {
  ...silent,
  source_tells: true,
  known: 900,
  unknown: 2,
  reasons: [{ message: 'The app may not ask for the permissions.', count: 2 }],
  lists: [{ count: 900, gates: [site], is_by_hand: false }],
  list_count: 1,
  open_matches: 1,
  narrowed: 3,
  checked_at: AT,
};
const source = (more = {}) =>
  ({
    id: 'source-1',
    project_id: PROJECT,
    name: 'Sample share',
    needs_audience: true,
    last_sync: null,
    ...more,
  }) as never;

beforeEach(() => {
  // jsdom has no dialogs yet.
  HTMLDialogElement.prototype.showModal ??= function show(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
  // The table draws only the rows that fit.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.nx = undefined;
});

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const value = (label: string) => screen.getAllByText(label)[0]?.nextElementSibling?.textContent;

function card(sharing: SourceSharing, answers: Parameters<typeof play>[0] = {}) {
  const engine = play({
    'GET /connections/source-1/access': () => [200, sharing],
    'PUT /connections/source-1/access': (_, body) => [200, { ...sharing, ...(body as object) }],
    ...answers,
  });
  render(
    <MemoryRouter>
      <SharingCard source={source()} onSaved={() => {}} />
    </MemoryRouter>,
  );
  return engine;
}

it('asks for an answer when the source cannot say it', async () => {
  const { calls } = card(silent);
  await screen.findByText('This source cannot tell the app who may see its documents.');
  expect(value('Entered by hand')).toBe('Nobody has said it yet');
  expect(value('Not known')).toBe('12 documents, restricted');
  expect(screen.queryByRole('button', { name: 'Enter by hand' })).toBeNull();
  press('Enter who may see them');
  press('Save');
  await screen.findByText('Choose one. The app keeps it for every document here.');
  fireEvent.click(screen.getByLabelText(/^Certain people and groups/));
  press('Save');
  await screen.findByText('Name at least one group or one person.');
  fireEvent.change(screen.getByLabelText(/^People/), { target: { value: 'ana, bo@x.example' } });
  press('Save');
  await screen.findByText('“ana” is not an email address.');
  fireEvent.change(screen.getByLabelText(/^People/), {
    target: { value: 'ana@company.example\nbo@company.example' },
  });
  fireEvent.change(screen.getByLabelText(/^Groups/), { target: { value: 'Claims handlers\n' } });
  press('Save');
  await waitFor(() =>
    expect(calls.find(({ call }) => call.startsWith('PUT'))?.body).toEqual({
      audience: 'chosen',
      people: ['ana@company.example', 'bo@company.example'],
      groups: ['Claims handlers'],
    }),
  );
});

it('shows what the source said, with where each access comes from', async () => {
  card(telling);
  await screen.findByText('For 2 documents, nobody knows who may see them.');
  screen.getByText('The app may not ask for the permissions. (2 documents)');
  expect(value('The source said it')).toBe('900 documents');
  screen.getByText(/^Claims handlers, Ana Novak, Everybody.* and 137 more$/);
  press('Show the list');
  screen.getByText('Group, 12 members. From “Claims”');
  screen.getByText(
    'Person, ana@company.example, deleted at the source. Given for the document itself',
  );
  screen.getByText('With a link, so only for those who have it');
  screen.getByText('And 137 more.');
  expect(screen.getByRole('link', { name: /^Show them/ }).getAttribute('href')).toBe(
    `/sources/access?project=${PROJECT}&source=source-1`,
  );
});

it('says that what was known before stays when the source did not answer', async () => {
  card({ ...telling, problem: { message: 'Google is broken.', next_step: 'Sync later.' } });
  await screen.findByText('Google is broken.');
  screen.getByText('Sync later. What was known before still counts.');
});

it('matches a group of the source with one of the sign-in service', async () => {
  const owners = {
    grantee: grantee('Claims Owners'),
    matched_by: null,
    matched_at: null,
    is_there: null,
    suggestion: null,
  };
  const saved = {
    ...owners,
    grantee: grantee('Claims Owners', { login: 'g-17' }),
    matched_by: 'Bo Example',
    matched_at: AT,
  };
  const { calls } = card(telling, {
    'GET /connections/source-1/identities': () => [200, list(owners)],
    'POST /identities/Claims%20Owners/match': () => [200, saved],
  });
  await screen.findByText('Not known for 1');
  press('Show the people and groups');
  fireEvent.click(await screen.findByText('Claims Owners'));
  fireEvent.change(screen.getByLabelText(/^Name or ID of the group/), {
    target: { value: ' g-17 ' },
  });
  press('Save');
  await screen.findByText(/^Entered by Bo Example/);
  press('Take back what was entered');
  await waitFor(() =>
    expect(calls.filter(({ call }) => call.startsWith('POST')).map(({ body }) => body)).toEqual([
      { login: 'g-17', undo: false },
      { login: null, undo: true },
    ]),
  );
});

it('leads to the documents that fewer people may see', async () => {
  play({ 'GET /access/narrowed': () => [200, list(row('one'))] });
  render(
    <MemoryRouter>
      <NarrowedNotice projectId={PROJECT} />
    </MemoryRouter>,
  );
  const link = await screen.findByRole('link', { name: 'Show them' });
  expect(link.getAttribute('href')).toBe(`/sources/access?project=${PROJECT}`);
});

it('names the sources that still need an answer', () => {
  render(
    <MemoryRouter>
      <MissingAudience
        sources={[source(), source({ id: '2', name: 'Site', needs_audience: false })]}
      />
    </MemoryRouter>,
  );
  expect(screen.getAllByRole('link').map((link) => link.textContent)).toEqual(['Sample share']);
});

it('does not connect a folder before somebody says who may see its documents', async () => {
  const { calls } = play({
    'GET /languages': () => [200, [{ code: 'en', name: 'English' }]],
    'POST /connections': () => [201, { id: 'new' }],
  });
  const onSaved = vi.fn();
  render(<ConnectForm projectId={PROJECT} onSaved={onSaved} onCancel={() => {}} />);
  fireEvent.change(screen.getByLabelText(/^Folder/), { target: { value: '/home/claims' } });
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Claims' } });
  press('Connect and look');
  await screen.findByText('Choose one. The app keeps it for every document here.');
  fireEvent.click(screen.getByLabelText(/^Only the people of this project/));
  press('Connect and look');
  await waitFor(() => expect(onSaved).toHaveBeenCalledWith('new', 'scope'));
  expect(calls.find(({ call }) => call.startsWith('POST'))?.body).toMatchObject({
    sharing: { audience: 'project', people: [], groups: [] },
  });
});

it('asks only where the source cannot say it', () => {
  play({});
  render(<ConnectForm projectId={PROJECT} onSaved={() => {}} onCancel={() => {}} />);
  const question = () => screen.queryByText('Who may see these documents?');
  fireEvent.click(screen.getByLabelText('In SharePoint'));
  expect(question()).toBeNull();
  screen.getByText('At each sync, the app also asks this source who may see each document.');
  fireEvent.click(screen.getByLabelText('In Azure Blob Storage'));
  expect(question()).not.toBeNull();
});

// One document

const access = {
  document_id: 'document-1',
  state: 'known',
  gates: [site, { grants: [grant('hr-team', {}, 'above', 'Secret')], count: 1 }],
  checked_at: AT,
  note: null,
  narrowed_at: null,
};

function document(found: object) {
  play({ 'GET /documents/document-1/access': () => [200, found] });
  render(
    <MemoryRouter>
      <WhoMaySee documentId="document-1" projectId={PROJECT} />
    </MemoryRouter>,
  );
}

it('says that a person has to pass each list', async () => {
  document(access);
  press('Who may see it');
  await screen.findByText('A person has to be on each of these lists.');
  screen.getByText('List 2');
  screen.getByText('Group. From “Secret”');
  screen.getByText(/^The source said this on/);
});

it('labels a document of which nobody knows it', async () => {
  document({ ...access, state: 'unknown', gates: [], checked_at: null, note: 'Nobody said it.' });
  await screen.findByText('Not known who may see it');
  press('Who may see it');
  screen.getByText('Nobody knows who may see this document. It counts as restricted.');
});

it('labels a document that fewer people may see now', async () => {
  document({ ...access, state: 'by_hand', gates: [{ grants: [], count: 0 }], narrowed_at: AT });
  await screen.findByText('Fewer people may see it than before');
  press('Who may see it');
  screen.getByText('Only the people of this project.');
  screen.getByRole('link', { name: 'Show who, and what was made from it' });
});

// Documents that fewer people may see now

const row = (id: string, more = {}) => ({
  document_id: id,
  name: `${id}.pdf`,
  path: `Claims/${id}.pdf`,
  source_id: 'source-1',
  source_name: 'Sample site',
  at: AT,
  lost: ['Cora Diaz'],
  lost_count: 1,
  ...more,
});
const node = (kind: string, id: string, label: string) => ({
  kind,
  id,
  label,
  digest: null,
  object_version: null,
  deleted: false,
  screen_path: `/there/${id}`,
  rows: null,
});

function narrowed() {
  const engine = play({
    'GET /connections': () => [200, list({ id: 'source-1', name: 'Sample site' })],
    'GET /access/narrowed': () => [
      200,
      list(row('one'), row('two', { lost: ['A', 'B', 'C', 'D'], lost_count: 4 })),
    ],
    'GET /api/v1/registry/trace': (path) =>
      path.searchParams.get('id') === 'one'
        ? [
            200,
            {
              groups: [
                { kind: 'dataset_version', count: 2 },
                { kind: 'version', count: 1 },
              ],
              nodes: [
                node('dataset_version', 'd1', 'Claims pairs, version 1'),
                node('dataset_version', 'd2', 'Claims pairs, version 2'),
                node('version', 'v1', 'Claims helper, version 1'),
              ],
            },
          ]
        : [404, { code: 'registry.trace_not_found', detail: 'Not there.', next_step: 'Go on.' }],
    'GET /documents/one/access': () => [200, { ...access, document_id: 'one', gates: [site] }],
    'POST /access/narrowed/settle': () => [200, { done: 0, not_done: 1 }],
  });
  render(
    <MemoryRouter>
      <NarrowedScreen params={{}} query={new URLSearchParams()} projectId={PROJECT} />
    </MemoryRouter>,
  );
  return engine;
}

it('names each dataset and model version that used the document', async () => {
  narrowed();
  await screen.findByText('2 dataset versions, 1 model version');
  await screen.findByText('Nothing yet');
  screen.getByText('A, B, C and 1 more');
  fireEvent.click(screen.getByText('one.pdf'));
  const panel = within(await screen.findByRole('dialog', { name: 'one.pdf' }));
  await panel.findByText('These can show what the document contained.');
  expect(panel.getByRole('link', { name: 'Claims helper, version 1' }).getAttribute('href')).toBe(
    '/there/v1',
  );
  await panel.findByText('Claims handlers');
});

it('takes documents off the list with a reason', async () => {
  const { calls } = narrowed();
  await screen.findByText('two.pdf');
  fireEvent.click(screen.getAllByRole('checkbox')[1] as HTMLElement);
  press('Take 1 document off the list');
  press('Take off the list');
  await screen.findByText('Write in a few words what you did.');
  fireEvent.change(screen.getByLabelText(/^What you did/), { target: { value: 'Trained again' } });
  press('Take off the list');
  await screen.findByText(
    '0 documents taken off the list. 1 document changed after you had looked, so they stay.',
  );
  expect(calls.find(({ call }) => call.startsWith('POST'))?.body).toEqual({
    project_id: PROJECT,
    document_ids: ['two'],
    reason: 'Trained again',
    as_of: AT,
  });
});
