import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactElement } from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import about from '../../../../../../sdk/pyproject.toml?raw';
import type { NxBridge } from '../../../preload/contract';
import { AccessScreen, dayIn, keyState } from './AccessScreen';
import { AgentsScreen } from './AgentsScreen';
import { EXAMPLES, guideText, PAGES } from './files';
import { FileScreen, GuideScreen } from './GuideScreen';
import { blocksOf } from './Markdown';
import { ReferenceScreen } from './ReferenceScreen';
import { RouteScreen } from './RouteScreen';
import { contentOf, type Description, routesOf, typeWords } from './reference';
import { TuningScreen } from './TuningScreen';
import { recordOf, wheel } from './wheel';
import { zipOf } from './zip';

// The simulated browser has no dialogs and no layout.
HTMLDialogElement.prototype.showModal = function showModal() {
  this.open = true;
};
HTMLDialogElement.prototype.close = function close() {
  this.open = false;
};
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

// Every name, key and number in this file is made up.
const OFF: Schemas['Access'] = {
  on: false,
  state: 'off',
  port: 17861,
  address: 'http://127.0.0.1:17861',
  reason: 'Scripts cannot call the app.',
  next_step: null,
};
const ON = { ...OFF, on: true, state: 'running' as const };
const KEY: Schemas['ApiKey'] = {
  id: '01900000-0000-7000-8000-000000000001',
  name: 'Night upload',
  kind: 'script',
  ending: 'wxyz',
  created_at: '2026-12-01T09:00:00Z',
  ends_at: '2099-01-31T10:30:00Z',
  taken_back_at: null,
  last_used_at: null,
};
const DESCRIPTION: Description = {
  tags: [{ name: 'projects', description: 'Projects' }],
  paths: {
    '/api/v1/projects': {
      post: {
        operationId: 'projects_create',
        summary: 'Create',
        description: 'Make a project. It is empty.\n\nA name is used once.',
        tags: ['projects'],
        parameters: [{ name: 'draft', in: 'query', schema: { type: 'boolean', default: false } }],
        requestBody: {
          content: { 'application/json': { schema: { $ref: '#/components/schemas/NewProject' } } },
        },
        responses: { 201: { content: { 'application/json': { schema: { type: 'string' } } } } },
        'x-audit': ['projects.created'],
      },
      get: { operationId: 'projects_list', summary: 'List', tags: ['projects'] },
    },
  },
  components: {
    schemas: {
      NewProject: {
        required: ['name'],
        properties: {
          name: { type: 'string', maxLength: 200, description: 'What people call it.' },
          kind: { $ref: '#/components/schemas/Kind' },
          parents: {
            anyOf: [
              { type: 'array', items: { $ref: '#/components/schemas/NewProject' } },
              { type: 'null' },
            ],
          },
        },
      },
      Kind: { enum: ['open', 'closed'], type: 'string' },
    },
  },
};

type Answer = unknown | ((body: unknown) => unknown);

function playEngine(answers: Record<string, Answer>) {
  const sent: { call: string; body: unknown }[] = [];
  const request = vi.fn<NxBridge['request']>(async ({ method, path, body }) => {
    const call = `${method} ${path.replace(/^\/api\/v1(\/api)?|\?.*$/g, '')}`;
    const data = body ? JSON.parse(body) : null;
    sent.push({ call, body: data });
    const answer = answers[call];
    const value = typeof answer === 'function' ? answer(data) : answer;
    return { status: 200, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return sent;
}

const show = (element: ReactElement) => render(<MemoryRouter>{element}</MemoryRouter>);

beforeEach(() => vi.useRealTimers());
afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('turns the API on and says who can call it', async () => {
  let access: Schemas['Access'] = OFF;
  const sent = playEngine({
    'GET /access': () => access,
    'GET /keys': [],
    'PUT /access': () => {
      access = ON;
      return access;
    },
  });
  show(<AccessScreen />);
  expect(await screen.findByText('Nobody')).toBeDefined();
  expect(screen.getByText('No key yet')).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Turn on' }));
  expect(await screen.findByText(/Programs on this computer that have a key/)).toBeDefined();
  expect(sent).toContainEqual({ call: 'PUT /access', body: { on: true, port: 17861 } });
  expect(screen.getByRole('button', { name: 'Turn off' })).toBeDefined();
});

it('says what to do when another program has the port, and looks again by itself', async () => {
  let access: Schemas['Access'] = {
    ...ON,
    state: 'port_taken',
    reason: 'Another program on this computer uses port 17861.',
    next_step: 'Close the other program.',
  };
  playEngine({ 'GET /access': () => access, 'GET /keys': [] });
  show(<AccessScreen />);
  expect(await screen.findByText('Close the other program.')).toBeDefined();
  expect(screen.getByText('On, but the port is taken')).toBeDefined();
  access = ON;
  await waitFor(() => expect(screen.queryByText('Close the other program.')).toBeNull(), {
    timeout: 5000,
  });
});

it('refuses a port that programs may not use', async () => {
  playEngine({ 'GET /access': ON, 'GET /keys': [] });
  show(<AccessScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Change the port' }));
  const field = screen.getByLabelText('Port');
  fireEvent.change(field, { target: { value: '80' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByText('Enter a number from 1024 to 65535.')).toBeDefined();
});

it('makes a key, shows it once, and takes it back', async () => {
  let keys: Schemas['ApiKey'][] = [];
  const sent = playEngine({
    'GET /access': OFF,
    'GET /keys': () => keys,
    'POST /keys': () => {
      keys = [KEY];
      return { key: 'nxapi-sample-wxyz', info: KEY };
    },
    [`DELETE /keys/${KEY.id}`]: () => {
      keys = [{ ...KEY, taken_back_at: '2026-12-25T10:00:00Z' }];
      return keys[0];
    },
  });
  show(<AccessScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Make a key' }));
  fireEvent.click(screen.getByRole('button', { name: 'Make the key' }));
  expect(await screen.findByText('Write what it is for.')).toBeDefined();
  fireEvent.change(screen.getByLabelText('What it is for'), {
    target: { value: 'Night upload' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Make the key' }));
  expect(await screen.findByText('nxapi-sample-wxyz')).toBeDefined();
  expect(sent.find(({ call }) => call === 'POST /keys')?.body).toEqual({
    kind: 'script',
    name: 'Night upload',
    ends_at: new Date(`${dayIn(90)}T23:59:59`).toISOString(),
  });
  expect(screen.getByText('The API is off, so no key works at the moment.')).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'I have stored it' }));
  expect(screen.queryByText('nxapi-sample-wxyz')).toBeNull();

  fireEvent.click(screen.getByRole('button', { name: 'Take back the key “Night upload”' }));
  fireEvent.click(screen.getByRole('button', { name: 'Take back the key' }));
  expect(await screen.findByText('Taken back')).toBeDefined();
  expect(screen.queryByRole('button', { name: /^Take back the key “/ })).toBeNull();
});

it('warns before a key ends', async () => {
  const soon = { ...KEY, ends_at: new Date(Date.now() + 3 * 24 * 3600_000 + 60_000).toISOString() };
  playEngine({ 'GET /access': ON, 'GET /keys': [soon] });
  show(<AccessScreen />);
  expect(await screen.findByText('The key “Night upload” ends in 3 days.')).toBeDefined();
});

it('knows when a key works', () => {
  const now = Date.parse('2026-12-25T00:00:00Z');
  expect(keyState(KEY, now).words).toBe('Works');
  expect(keyState({ ...KEY, ends_at: '2026-12-25T00:00:00Z' }, now).words).toBe('Ended');
  expect(keyState({ ...KEY, taken_back_at: '2026-12-02T00:00:00Z' }, now).works).toBe(false);
});

it('counts days over the end of a year', () => {
  expect(dayIn(0, new Date(2026, 11, 25))).toBe('2026-12-25');
  expect(dayIn(90, new Date(2026, 11, 25))).toBe('2027-03-25');
});

it('shows the whole guide, and nothing of it as raw marks', () => {
  const { container } = show(<GuideScreen />);
  expect(screen.getByRole('heading', { name: 'Turn it on' })).toBeDefined();
  expect(container.textContent).toContain('python upload.py PROJECT_ID sample-documents');
  const text = [...container.querySelectorAll('p, li, h2')].map((it) => it.textContent).join('\n');
  expect(text).not.toMatch(/\*\*|\]\(|```|^#|^\|/m);
  const links = [...container.querySelectorAll('a')].map((it) => it.getAttribute('href'));
  expect(links).toContain('/api/guide/examples%2Fnx_api.py');
});

it.each(PAGES)('shows the page %s, and nothing of it as raw marks', async (page) => {
  const { container } = show(<FileScreen params={{ file: page }} query={new URLSearchParams()} />);
  await waitFor(() => expect(container.querySelector('h1')?.textContent).not.toBe(page));
  const parts = [...container.querySelectorAll('p, li, h2, td')];
  expect(parts.length).toBeGreaterThan(0);
  for (const part of parts) expect(part.textContent).not.toMatch(/\*\*|\]\(|```|^#|^\|/);
});

it('leads from each link of the guide to a file that is there', async () => {
  const text = PAGES.map(guideText).join('\n');
  const links = [...text.matchAll(/\]\(([^)]+\.\w+)\)/g)].map((it) => it[1] ?? '');
  const targets = [...new Set(links)].filter((target) => !target.startsWith('https://'));
  expect(targets).toContain('examples/sdk/file_to_tested_model.py');
  for (const target of targets) {
    const query = new URLSearchParams();
    show(<FileScreen params={{ file: target ?? '' }} query={query} />);
    await waitFor(() => expect(screen.queryByText('Opening the file')).toBeNull());
    expect(screen.queryByText('The guide has no such file')).toBeNull();
    cleanup();
  }
  show(<FileScreen params={{ file: 'nothing.py' }} query={new URLSearchParams()} />);
  expect(await screen.findByText('The guide has no such file')).toBeDefined();
});

it('has every example that the guide needs', () => {
  expect(EXAMPLES).toContain('examples/nx_api.py');
  expect(EXAMPLES).toContain('examples/sample-claims.jsonl');
  expect(EXAMPLES).toContain('examples/sample-documents/rules/meals.txt');
  expect(EXAMPLES.filter((path) => !/^examples\/[\w/-]+\.(py|jsonl|txt)$/.test(path))).toEqual([]);
});

it('reads the marks of the guide', () => {
  const text =
    '# Title\n\nOne\ntwo.\n\n- a\n- b\n\n1. c\n2. d\n\n```\nx\n\ny\n```\n\n```python\nz = 1\n```\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n';
  expect(blocksOf(text)).toEqual([
    { kind: 'heading', level: 1, text: 'Title' },
    { kind: 'text', text: 'One two.' },
    { kind: 'list', items: ['a', 'b'] },
    { kind: 'steps', items: ['c', 'd'] },
    { kind: 'code', language: '', text: 'x\n\ny' },
    { kind: 'code', language: 'python', text: 'z = 1' },
    { kind: 'table', head: ['A', 'B'], rows: [['1', '2']] },
  ]);
});

it('writes a ZIP file with the right checksum', async () => {
  const bytes = new Uint8Array(await zipOf([{ name: 'a.txt', text: '123456789' }]).arrayBuffer());
  const view = new DataView(bytes.buffer);
  expect(view.getUint32(0, true)).toBe(0x04034b50);
  // The check value of CRC-32 for these nine digits: https://reveng.sourceforge.io/crc-catalogue/
  expect(view.getUint32(14, true)).toBe(0xcbf43926);
  expect(view.getUint16(bytes.length - 12, true)).toBe(1);
});

it('makes the Python package as a file that pip takes', async () => {
  const { name, entries } = await wheel();
  const texts = new Map(entries.map((entry) => [entry.name, entry.text]));
  const version = /^version = "(.*?)"/m.exec(about)?.[1];
  expect(name).toBe(`nx_finetuning-${version}-py3-none-any.whl`);
  const place = `nx_finetuning-${version}.dist-info`;
  expect([...texts.keys()]).toEqual(
    expect.arrayContaining(['nx_finetuning/__init__.py', 'nx_finetuning/py.typed']),
  );
  // What is said twice says the same.
  const metadata = texts.get(`${place}/METADATA`);
  expect(metadata).toContain(`Version: ${version}\n`);
  expect(metadata).toContain(`Requires-Python: ${/requires-python = "(.*?)"/.exec(about)?.[1]}`);
  expect(metadata).toContain(`Requires-Dist: ${/keyring = \["(.*?)"\]/.exec(about)?.[1]} ;`);
  const [, tools, since] = /^mcp = \["(.*?); (.*?)"\]/m.exec(about) ?? [];
  expect(metadata).toContain(`Requires-Dist: ${tools} ; ${since} and extra == "mcp"`);
  expect(texts.get(`${place}/entry_points.txt`)).toContain(
    /^nxft = "(.*?)"/m.exec(about)?.[1] ?? 'nothing',
  );
  const lines = (texts.get(`${place}/RECORD`) ?? '').trim().split('\n');
  expect(lines.map((line) => line.split(',')[0])).toEqual([...texts.keys()]);
  expect(lines.at(-1)).toBe(`${place}/RECORD,,`);
  // The example of FIPS 180-2 for SHA-256, written as a wheel wants it.
  const digest = 'ungWv48Bz-pBQUDeXa4iI7ADYaOWF3qctBD_YfIAFa0';
  expect(await recordOf({ name: 'a.py', text: 'abc' })).toBe(`a.py,sha256=${digest},3`);
});

it('puts the types of the reference into words', () => {
  const known = DESCRIPTION.components?.schemas;
  expect(typeWords({ $ref: '#/components/schemas/Kind' }, known)).toBe('"open", "closed"');
  expect(typeWords({ $ref: '#/components/schemas/NewProject' }, known)).toBe('NewProject');
  expect(typeWords({ anyOf: [{ type: 'integer' }, { type: 'null' }] })).toBe(
    'whole number, or null',
  );
  expect(typeWords({ type: 'array', items: { type: 'string', format: 'date-time' } })).toBe(
    'list of time',
  );
  expect(typeWords({ type: 'object', additionalProperties: { type: 'number' } })).toBe(
    'names, each with number',
  );
  expect(typeWords(undefined)).toBe('anything');
});

it('describes a kind of data once, also when it holds itself', () => {
  const [route] = routesOf(DESCRIPTION);
  const body = contentOf(route?.about.requestBody, DESCRIPTION);
  expect(body?.type).toBe('NewProject');
  expect(body?.shapes.map((shape) => shape.name)).toEqual(['NewProject']);
  expect(body?.shapes[0]?.fields[0]).toEqual({
    name: 'name',
    type: 'text',
    required: true,
    about: 'What people call it. At most 200 characters.',
  });
});

it('finds a route and shows what to send', async () => {
  playEngine({ 'GET /reference': DESCRIPTION });
  show(<ReferenceScreen />);
  expect(await screen.findByText('2 routes')).toBeDefined();
  fireEvent.change(screen.getByLabelText('Find a route'), { target: { value: 'make post' } });
  expect(await screen.findByText('1 route')).toBeDefined();
  cleanup();

  show(<RouteScreen params={{ route: 'projects_create' }} query={new URLSearchParams()} />);
  expect(await screen.findByRole('heading', { name: 'Make a project' })).toBeDefined();
  expect(screen.getByText('POST /api/v1/projects')).toBeDefined();
  expect(screen.getByText('projects.created')).toBeDefined();
  expect(screen.getByText('A name is used once.', { exact: false })).toBeDefined();
  const body = screen.getByRole('region', { name: 'NewProject' });
  expect(within(body).getByText('list of NewProject, or null')).toBeDefined();
  expect(screen.getByText('Without it: false.')).toBeDefined();
});

it('says so when a route is not in this version', async () => {
  playEngine({ 'GET /reference': DESCRIPTION });
  show(<RouteScreen params={{ route: 'gone' }} query={new URLSearchParams()} />);
  expect(await screen.findByText('This version of the app has no such route')).toBeDefined();
});

const ERRAND: Schemas['Errand'] = {
  id: 'e1',
  project_id: 'p1',
  agent: 'SAMPLE agent',
  kind: 'money',
  title: 'Test version 3 of “SAMPLE Claims”',
  facts: ['120 cases, 40 of them blind', 'It costs about 2.10 EUR'],
  state: 'waiting',
  asked_at: '2026-12-20T09:00:00Z',
  ends_at: '2026-12-21T09:00:00Z',
  decided_at: null,
  decided_by: null,
  done_at: null,
  place: '/api/agents',
  reason: '',
};

it('asks a person before an agent costs money, and keeps what was typed while it looks again', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let errands: Schemas['Errand'][] = [ERRAND];
  const sent = playEngine({
    'GET /errands': () => errands,
    'POST /errands/e1/answer': () => {
      errands = [
        { ...ERRAND, state: 'allowed', decided_at: '2026-12-20T10:00:00Z', decided_by: 'Kim' },
      ];
      return errands[0];
    },
  });
  show(<AgentsScreen />);
  const question = await screen.findByRole('region', { name: ERRAND.title });
  expect(within(question).getByText('This can cost money')).toBeDefined();
  expect(within(question).getByText('It costs about 2.10 EUR')).toBeDefined();
  expect(within(question).getByText(/The agent “SAMPLE agent” asked/)).toBeDefined();
  fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'Within the budget' } });

  const looks = () => sent.filter(({ call }) => call === 'GET /errands').length;
  const before = looks();
  await vi.advanceTimersByTimeAsync(5000);
  await waitFor(() => expect(looks()).toBeGreaterThan(before));
  expect(screen.getByLabelText<HTMLInputElement>('Reason').value).toBe('Within the budget');

  fireEvent.click(screen.getByRole('button', { name: 'Allow it once' }));
  expect(await screen.findByText('No agent waits for you')).toBeDefined();
  expect(sent).toContainEqual({
    call: 'POST /errands/e1/answer',
    body: { allow: true, reason: 'Within the budget' },
  });
  expect(screen.getByText('Allowed, not done yet')).toBeDefined();
});

it('shows why an answer did not arrive, and lets the person answer again', async () => {
  playEngine({ 'GET /errands': [{ ...ERRAND, kind: 'deletes' }] });
  const answers = window.nx?.request;
  window.nx = {
    request: async (wanted) =>
      wanted.method === 'POST'
        ? {
            status: 409,
            contentType: 'application/problem+json',
            body: JSON.stringify({
              title: 'This clashes',
              status: 409,
              code: 'api.errand_answered',
              detail: 'Somebody has answered already.',
              next_step: 'Load the page again.',
            }),
          }
        : (answers as NxBridge['request'])(wanted),
  };
  show(<AgentsScreen />);
  expect(await screen.findByText('This deletes something for good')).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Refuse' }));
  expect(await screen.findByText('Somebody has answered already.')).toBeDefined();
  expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Refuse' }).disabled).toBe(false);
});

it('has guides without parts inside a list, because the screen shows a list line by line', () => {
  for (const page of PAGES)
    expect(guideText(page)?.match(/^[ \t]+(```|[-*] |\d+\. ).*$/m)?.[0], page).toBeUndefined();
});

const LINES = [
  { id: 'line-1', name: 'SAMPLE Claims triage' },
  { id: 'line-2', name: 'SAMPLE Letters' },
];
const JOB: Schemas['TuningJobSummary'] = {
  id: 'ftjob-1',
  model: 'gpt-sample-mini',
  model_id: 'sample/student-8b',
  status: 'queued',
  dataset_version_id: 'd1',
  run_id: null,
  version_id: null,
  waits_for: 'Nobody has approved the dataset “claims”.',
  next_step: 'Ask an owner of the data.',
  place: '/registry/gates/g1',
  problem: null,
  created_at: '2026-12-25T09:00:00Z',
  ended_at: null,
};
const NOTHING_CHOSEN: Schemas['TuningSettings'] = {
  line_id: 'line-1',
  project_id: 'p1',
  path: '/api/openai/line-1',
  names: {},
  written_by: null,
  writer_model_id: null,
  licence: '',
  target_id: 'local',
  missing: ['who wrote the answers in the files', 'what allows the use of the data'],
  changed_at: null,
};
const TUNING: Schemas['TuningOverview'] = {
  settings: NOTHING_CHOSEN,
  address: 'http://127.0.0.1:17861/api/v1/api/openai/line-1',
  is_on: true,
  jobs: [],
};
const LISTS = {
  'GET /training/lines': LINES,
  'GET /training/options': {
    models: [
      { id: 'sample/student-8b', name: 'SAMPLE Student 8B', blocked_reason: null },
      {
        id: 'sample/closed-8b',
        name: 'SAMPLE Closed 8B',
        blocked_reason: 'Its licence forbids it',
      },
    ],
    targets: [{ id: 'local', name: 'This computer' }],
  },
  'GET /catalogue/models': { items: [{ id: 'sample/teacher', name: 'SAMPLE Teacher' }] },
};
const showTuning = (where = 'project=p1') =>
  show(<TuningScreen projectId={null} query={new URLSearchParams(where)} params={{}} />);

it('takes what a script cannot say, and shows the address for it', async () => {
  let now = TUNING;
  const sent = playEngine({
    ...LISTS,
    'GET /lines/line-1/tuning': () => now,
    'PUT /lines/line-1/tuning': (body: unknown) => {
      const settings = { ...NOTHING_CHOSEN, ...(body as object), missing: [] };
      now = { ...TUNING, settings };
      return settings;
    },
  });
  showTuning();
  expect(await screen.findByText(`OPENAI_BASE_URL=${TUNING.address}`)).toBeDefined();
  expect(screen.getByText('No job can start yet')).toBeDefined();
  fireEvent.click(await screen.findByRole('button', { name: 'Add a name' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByText('Give each line a name and a model, or remove it.')).toBeDefined();

  fireEvent.change(screen.getByLabelText('Name in the script'), {
    target: { value: ' gpt-sample-mini ' },
  });
  const model = screen.getByLabelText<HTMLSelectElement>('Model that is trained');
  expect(within(model).getByText<HTMLOptionElement>(/Closed 8B \(Its licence/).disabled).toBe(true);
  fireEvent.change(model, { target: { value: 'sample/student-8b' } });
  fireEvent.click(screen.getByLabelText('A model'));
  fireEvent.change(screen.getByLabelText(/^What allows you to use the data/), {
    target: { value: 'Our own data' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByText('Choose the model that wrote the answers.')).toBeDefined();
  fireEvent.change(screen.getByLabelText('Model that wrote the answers'), {
    target: { value: 'sample/teacher' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(screen.queryByText('No job can start yet')).toBeNull());
  expect(sent.find(({ call }) => call === 'PUT /lines/line-1/tuning')?.body).toEqual({
    names: { 'gpt-sample-mini': 'sample/student-8b' },
    written_by: 'model',
    writer_model_id: 'sample/teacher',
    licence: 'Our own data',
    target_id: 'local',
  });
});

it('shows what a job of a script waits for, and looks again when somebody asks', async () => {
  let jobs = [JOB];
  const sent = playEngine({
    ...LISTS,
    'GET /lines/line-1/tuning': () => ({ ...TUNING, is_on: false, jobs }),
    'POST /lines/line-1/tuning/ftjob-1/go-on': () => {
      jobs = [{ ...JOB, status: 'succeeded', version_id: 'v1', waits_for: null }];
      return jobs[0];
    },
  });
  showTuning();
  expect(await screen.findByText('Waits for you')).toBeDefined();
  expect(screen.getByText('Scripts get no answer now')).toBeDefined();
  expect(screen.getByText(/Nobody has approved the dataset “claims”/)).toBeDefined();
  expect(screen.getByRole('link', { name: 'Open the page' }).getAttribute('href')).toBe(
    '/registry/gates/g1',
  );
  fireEvent.click(screen.getByRole('button', { name: /^Look again whether the job/ }));
  const done = await screen.findByRole('link', { name: 'A new candidate, open it' });
  expect(done.getAttribute('href')).toBe('/registry/versions/v1');
  expect(screen.getByText('Done')).toBeDefined();
  expect(sent.some(({ call }) => call.endsWith('/go-on'))).toBe(true);
});

it('opens the model line of the address, and says when there is none', async () => {
  playEngine({
    ...LISTS,
    'GET /lines/line-2/tuning': {
      ...TUNING,
      address: null,
      settings: { ...NOTHING_CHOSEN, line_id: 'line-2', path: '/api/openai/line-2' },
      jobs: [{ ...JOB, status: 'failed', waits_for: null, problem: 'Somebody said no.' }],
    },
  });
  showTuning('project=p1&line=line-2');
  expect(
    await screen.findByText(`OPENAI_BASE_URL=${window.location.origin}/api/v1/api/openai/line-2`),
  ).toBeDefined();
  expect(screen.getByRole<HTMLSelectElement>('combobox', { name: 'Model line' }).value).toBe(
    'line-2',
  );
  expect(screen.getByText('Somebody said no.')).toBeDefined();
  cleanup();

  playEngine({ 'GET /training/lines': [] });
  showTuning();
  expect(await screen.findByText('This project has no model line yet')).toBeDefined();
  cleanup();
  showTuning('');
  expect(screen.getByText('No project is open')).toBeDefined();
});
