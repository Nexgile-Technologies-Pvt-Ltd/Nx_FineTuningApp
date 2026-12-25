import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { DatasetCardScreen, ModelCardScreen } from './CardScreen';
import { InventoryScreen } from './InventoryScreen';

type Page = Schemas['CardPage'];
type Template = Schemas['CardTemplateView'];

const page = (purpose: string | null, share: string): Page => ({
  title: 'Claims triage, v2',
  subtitle: 'Model card, made 2026-12-25 09:00 UTC',
  file_stem: 'model-card-claims-triage-v2-2026-12-25',
  sample_data: false,
  sections: [
    {
      title: 'Purpose and responsibility',
      fields: [
        { key: 'purpose', label: 'Purpose', value: purpose, by_person: true },
        { key: 'owner', label: 'Owner', value: 'Dana', by_person: true },
      ],
      tables: [],
    },
    {
      title: 'Tests',
      fields: [{ key: 'precision', label: 'Precision', value: null, by_person: false }],
      tables: [
        {
          key: 'scores',
          label: 'Scores',
          heads: ['Part', 'Passed'],
          rows: [['All cases', share]],
          none: 'Never tested.',
        },
      ],
    },
  ],
});

const card: Schemas['ModelCardView'] = {
  version_id: 'v2',
  texts: { purpose: null, limits: null, owner: 'Dana', risk_class: null },
  texts_from: null,
  now: page(null, '91.0%'),
  released: [
    { decision_id: 'd1', made_at: '2026-12-20T09:00:00Z', page: page('Sorts claims.', '90.0%') },
  ],
  datasets: [{ version_id: 's1', name: 'Claims, version 2' }],
};

const template: Template = {
  id: 't1',
  kind: 'model',
  name: 'Model file',
  file_name: 'model-file.docx',
  format: 'docx',
  places: [
    { place: 'Owner', field: 'owner' },
    { place: 'Known weaknesses', field: null },
  ],
  changed_by: 'Dana',
  changed_at: '2026-12-25T09:00:00Z',
};
const fields = [
  { key: 'owner', label: 'Owner' },
  { key: 'limits', label: 'Limits' },
];

type Call = Parameters<Bridge['request']>[0];

/** Play the engine. An answer can depend on what was sent before. */
function playEngine(answer: (address: string, call: Call) => unknown) {
  const request = vi.fn<Bridge['request']>(async (call) => {
    const address = call.path.replace('/api/v1/registry', '');
    const body = answer(`${call.method} ${address}`, call);
    const status = body === undefined ? 404 : 200;
    return { status, contentType: 'application/json', body: JSON.stringify(body ?? {}) };
  });
  window.nx = { request } as Bridge;
  return request;
}

function sent(request: ReturnType<typeof playEngine>, method: string): unknown[] {
  return request.mock.calls
    .filter(([call]) => call.method === method)
    .map(([call]) => JSON.parse(call.body ?? '{}'));
}

const screenProps = (id: string) => ({ params: { id }, query: new URLSearchParams() });

// jsdom has no `showModal`. The browser tests use the real one.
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
  vi.restoreAllMocks();
  window.nx = undefined;
});

it('marks an empty text and a number that nobody knows, each in its own words', async () => {
  playEngine((address) =>
    address.startsWith('GET /card-templates') ? { fields, templates: [] } : card,
  );
  render(<ModelCardScreen {...screenProps('v2')} />, { wrapper: MemoryRouter });
  expect(await screen.findByText('Not filled in')).toBeTruthy();
  expect(screen.getByText('1 field is empty')).toBeTruthy();
  expect(screen.getByText('Not known')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Card of Claims, version 2' })).toBeTruthy();
});

it('sends only the four texts, and an empty box as nothing', async () => {
  let texts = card.texts;
  const request = playEngine((address, call) => {
    if (address.startsWith('GET /card-templates')) return { fields, templates: [] };
    if (call.method === 'PUT') texts = JSON.parse(call.body ?? '{}');
    return { ...card, texts, now: page(texts.purpose ?? null, '91.0%') };
  });
  render(<ModelCardScreen {...screenProps('v2')} />, { wrapper: MemoryRouter });
  fireEvent.click(await screen.findByRole('button', { name: 'Write the texts' }));
  fireEvent.change(screen.getByLabelText('Purpose (optional)'), {
    target: { value: ' Sorts claims. ' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Save the texts' }));
  expect(await screen.findByText('Sorts claims.')).toBeTruthy();
  expect(sent(request, 'PUT')).toEqual([
    { purpose: 'Sorts claims.', limits: null, owner: 'Dana', risk_class: null },
  ]);
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('shows the copy of a release, which cannot be changed', async () => {
  playEngine((address) =>
    address.startsWith('GET /card-templates') ? { fields, templates: [] } : card,
  );
  render(<ModelCardScreen {...screenProps('v2')} />, { wrapper: MemoryRouter });
  const copies = await screen.findByLabelText('Which copy');
  expect(screen.getByText('91.0%')).toBeTruthy();
  fireEvent.change(copies, { target: { value: 'd1' } });
  expect(screen.getByText('90.0%')).toBeTruthy();
  expect(screen.getByText('Sorts claims.')).toBeTruthy();
  expect(screen.getByText('This is the copy of a release')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Write the texts' })).toBeNull();
});

it('says from which version the texts were taken over', async () => {
  playEngine((address) =>
    address.startsWith('GET /card-templates')
      ? { fields, templates: [] }
      : { ...card, texts_from: 'v1' },
  );
  render(<ModelCardScreen {...screenProps('v2')} />, { wrapper: MemoryRouter });
  expect(await screen.findByText('The texts come from v1')).toBeTruthy();
});

it('asks for no risk class on the card of a dataset', async () => {
  playEngine((address) =>
    address.startsWith('GET /card-templates')
      ? { fields, templates: [] }
      : { version_id: 's1', texts: card.texts, now: card.now },
  );
  render(<DatasetCardScreen {...screenProps('s1')} />, { wrapper: MemoryRouter });
  expect(await screen.findByText('The card names no document and no person')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Write the texts' }));
  expect(screen.getByLabelText(/^Limits/)).toBeTruthy();
  expect(screen.queryByLabelText(/^Risk class/)).toBeNull();
});

it('saves the copy that is on the screen in a template of the customer', async () => {
  playEngine((address) =>
    address.startsWith('GET /card-templates') ? { fields, templates: [template] } : card,
  );
  const links: HTMLAnchorElement[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function click(
    this: HTMLAnchorElement,
  ) {
    links.push(this);
  });
  render(<ModelCardScreen {...screenProps('v2')} />, { wrapper: MemoryRouter });
  fireEvent.change(await screen.findByLabelText('Which copy'), { target: { value: 'd1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save as' }));
  fireEvent.click(await screen.findByRole('menuitem', { name: 'Your template “Model file”' }));
  expect(
    await screen.findByText('Saved model-card-claims-triage-v2-2026-12-25.docx.'),
  ).toBeTruthy();
  expect(links[0]?.getAttribute('href')).toBe(
    '/api/v1/registry/versions/v2/card/file?decision_id=d1&template_id=t1',
  );
});

it('adds a template and matches its places by hand', async () => {
  let templates: Template[] = [];
  const request = playEngine((address, call) => {
    if (call.method === 'POST') templates = [template];
    if (call.method === 'PUT') {
      templates = [{ ...template, places: JSON.parse(call.body ?? '{}').places }];
    }
    if (call.method !== 'GET') return templates[0];
    return address.startsWith('GET /card-templates') ? { fields, templates } : card;
  });
  const { container } = render(<ModelCardScreen {...screenProps('v2')} />, {
    wrapper: MemoryRouter,
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Your own templates' }));
  expect(await screen.findByText('No template yet')).toBeTruthy();
  const chooser = container.ownerDocument.querySelector('input[type="file"]');
  if (!chooser) throw new Error('There is no file chooser.');
  fireEvent.change(chooser, { target: { files: [new File(['abc'], 'model-file.docx')] } });

  const dialog = await screen.findByRole('dialog', { name: 'Match “Model file”' });
  const open = await within(dialog).findByLabelText('Known weaknesses');
  expect((within(dialog).getByLabelText('Owner') as HTMLSelectElement).value).toBe('owner');
  fireEvent.change(open, { target: { value: 'limits' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save the match' }));

  expect(await screen.findByText('Every place is matched')).toBeTruthy();
  expect(sent(request, 'POST')).toEqual([
    { kind: 'model', name: '', file_name: 'model-file.docx', content_base64: btoa('abc') },
  ]);
  expect(sent(request, 'PUT')).toEqual([
    {
      places: [
        { place: 'Owner', field: 'owner' },
        { place: 'Known weaknesses', field: 'limits' },
      ],
    },
  ]);
});

const row: Schemas['InventoryRow'] = {
  version_id: 'v2',
  line_id: 'l1',
  model: 'Claims triage',
  version: 'v2',
  project: 'Claims',
  business_unit: null,
  status: 'Live',
  traffic_percent: 100,
  owner: 'Dana',
  risk_class: null,
  purpose: 'Sorts claims.',
  base_model: 'Tiny model',
  base_licence: 'Apache-2.0',
  method: 'Fine-tuning with LoRA',
  first_live_at: '2026-12-20T09:00:00Z',
  last_live_until: null,
  tested_at: null,
  test_share: null,
  test_low: null,
  test_high: null,
  test_cases: null,
  released_by: 'Dana',
};

it('lists what was live, and the rest only when asked', async () => {
  const request = playEngine((address) => {
    if (address.startsWith('GET /card-templates')) return { fields, templates: [] };
    const all = address.endsWith('also_never_live=true');
    const candidate = { ...row, version_id: 'v3', version: 'v3', status: 'Candidate' };
    const rows = all ? [row, candidate] : [row];
    return { file_stem: 'model-inventory-2026-12-25', rows, not_filled_in: rows.length };
  });
  render(<InventoryScreen />, { wrapper: MemoryRouter });
  expect(await screen.findByText('Claims triage, v2')).toBeTruthy();
  expect(screen.getByText('Not filled in')).toBeTruthy();
  expect(screen.getByText('Never tested')).toBeTruthy();
  expect(screen.getByText('1 version has no purpose or no risk class')).toBeTruthy();
  fireEvent.click(screen.getByLabelText('Also list versions that never answered real users'));
  expect(await screen.findByText('Claims triage, v3')).toBeTruthy();
  await waitFor(() =>
    expect(request.mock.calls.at(-1)?.[0].path).toContain('also_never_live=true'),
  );
});
