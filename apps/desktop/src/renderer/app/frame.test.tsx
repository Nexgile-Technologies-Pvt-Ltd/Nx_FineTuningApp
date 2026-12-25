import { type Loadable, useUnsavedChanges } from '@nexgile/ui';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useEffect, useState } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { EngineState } from '../../preload/contract';
import { FrameProvider, frameRoutes } from './App';
import { EngineStart, useEngineState } from './engine-state';
import type { Feature, ScreenProps, SearchHit } from './feature';
import type { JobSource } from './JobTray';
import type { Job } from './jobs';
import type { ProjectChoice } from './projects';
import { type MyRights, RightsProvider, useRights } from './rights';
import { menuEntries, openEntry } from './SideMenu';
import { saveFile } from './save-file';

beforeAll(() => {
  // jsdom has no `showModal`.
  HTMLDialogElement.prototype.showModal = function show() {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function close() {
    this.open = false;
  };
  window.scrollTo = () => undefined;
});

beforeEach(() => localStorage.clear());
afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const PROJECTS: ProjectChoice[] = [
  { id: 'p1', name: 'Sample: Claims', businessUnit: 'Claims', archived: false, sample: false },
  { id: 'p2', name: 'Sample: Service', businessUnit: 'Service', archived: false, sample: false },
  { id: 'p3', name: 'Sample: Old', businessUnit: 'Claims', archived: true, sample: false },
];

const ready = <T,>(data: T): Loadable<T> => ({
  status: 'ready',
  data,
  at: 0,
  refreshing: false,
  problem: null,
  reload: () => undefined,
});

function Things({ projectId }: ScreenProps) {
  const [notes, setNotes] = useState('');
  return (
    <>
      <h1 tabIndex={-1}>Things</h1>
      <p>Things of {projectId ?? 'no project'}</p>
      <label>
        Notes
        <input value={notes} onChange={(event) => setNotes(event.target.value)} />
      </label>
    </>
  );
}

/** Like many screens of one thing: another heading takes the place of the first one. */
function Late() {
  const [name, setName] = useState<string | null>(null);
  useEffect(() => {
    const timer = setTimeout(() => setName('Loaded'), 30);
    return () => clearTimeout(timer);
  }, []);
  if (name === null) return <h1 tabIndex={-1}>Loading</h1>;
  return (
    <section>
      <h1 tabIndex={-1}>{name}</h1>
      <button type="button">Do it</button>
    </section>
  );
}

function Form() {
  const [text, setText] = useState('');
  useUnsavedChanges(text !== '');
  return (
    <>
      <h1 tabIndex={-1}>Form</h1>
      <input aria-label="Text" value={text} onChange={(event) => setText(event.target.value)} />
    </>
  );
}

function Broken(): never {
  throw new Error('made to fail');
}

function Ask() {
  const can = useRights();
  const asked = [can('build', 'p1'), can('build', 'p2'), can('manage', null), can('look', 'p2')];
  return <p>{asked.join(' ')}</p>;
}

function features(search?: Feature['search']): Feature[] {
  return [
    {
      module: 'things',
      menu: [
        { label: 'Things', icon: 'table', path: '/things', group: 'data', order: 20 },
        { label: 'Form', icon: 'edit', path: '/things/form', group: 'data', order: 10 },
        { label: 'Broken', icon: 'stateBad', path: '/broken', group: 'system', needs: 'build' },
      ],
      routes: [
        { path: '/things', title: 'Things', screen: Things },
        { path: '/things/form', title: 'Form', screen: Form },
        { path: '/broken', title: 'Broken', screen: Broken },
        { path: '/late', title: 'Late', screen: Late },
      ],
      topBar: () => <p>At the end of the bar</p>,
      ...(search ? { search } : {}),
    },
  ];
}

interface Options {
  at?: string;
  above?: Feature['aboveScreens'];
  search?: Feature['search'];
  jobs?: JobSource;
  engineState?: EngineState;
  projects?: Loadable<readonly ProjectChoice[]>;
  rights?: MyRights;
}

function open(options: Options = {}) {
  const all = features(options.search).map((one) =>
    options.above ? { ...one, aboveScreens: options.above } : one,
  );
  const router = createMemoryRouter(frameRoutes(all), {
    initialEntries: [options.at ?? '/things'],
  });
  render(
    <FrameProvider
      state={{
        status: {
          version: '0.0.0',
          modules: [{ name: 'other', title: 'Other part', source: 'fake' }],
          sample_data_from: ['other'],
          workspace: null,
          workspace_problem: null,
        },
        engineState: options.engineState ?? { status: 'ready', attempt: 0 },
        features: all,
        jobs: options.jobs ?? null,
        projects: options.projects ?? ready(PROJECTS),
        rights: options.rights ?? null,
      }}
    >
      <RouterProvider router={router} />
    </FrameProvider>,
  );
  return router;
}

const heading = (name: string) => screen.findByRole('heading', { level: 1, name });

it('has a place for a small part of a module in the top bar', async () => {
  open();
  await heading('Things');
  expect(within(screen.getByRole('banner')).getByText('At the end of the bar')).toBeTruthy();
});

describe('a part of a module above the screens', () => {
  it('stands there on every screen', async () => {
    const router = open({ above: () => <p>Above</p> });
    await heading('Things');
    expect(within(screen.getByRole('main')).getByText('Above')).toBeTruthy();
    await act(() => router.navigate('/things/form'));
    await heading('Form');
    expect(screen.getByText('Above')).toBeTruthy();
  });

  it('does not take the screen with it when it breaks', async () => {
    const log = vi.spyOn(console, 'error').mockImplementation(() => {});
    open({ above: Broken });
    await heading('Things');
    expect(log).toHaveBeenCalled();
    log.mockRestore();
  });
});

describe('the menu', () => {
  it('follows the modules, in the order of the groups', () => {
    open();
    const links = within(screen.getByRole('navigation', { name: 'Main' })).getAllByRole('link');
    expect(links.map((link) => link.textContent)).toEqual(['Form', 'Things', 'Broken', 'Settings']);
    expect(links[1]?.getAttribute('aria-current')).toBe('page');
    expect(links[0]?.getAttribute('aria-current')).toBeNull();
  });

  it('marks the entry with the longest path that fits', () => {
    const entries = menuEntries(features());
    expect(openEntry(entries, '/things/form/new')?.path).toBe('/things/form');
    expect(openEntry(entries, '/things/12')?.path).toBe('/things');
    expect(openEntry(entries, '/thingsandmore')).toBeNull();
  });

  it('names the parts that give made-up data', () => {
    open();
    expect(screen.getByText(/made-up data: other\./)).toBeTruthy();
  });
});

describe('the rights on the team server', () => {
  const VIEWER: MyRights = { everywhere: [], projects: [{ project_id: 'p1', rights: ['look'] }] };

  it('leaves out of the menu and the search what the person can do in no project', async () => {
    open({ rights: VIEWER });
    await heading('Things');
    const labels = () =>
      within(screen.getByRole('navigation', { name: 'Main' }))
        .getAllByRole('link')
        .map((link) => link.textContent);
    expect(labels()).toEqual(['Form', 'Things', 'Settings']);
    const box = screen.getByRole('combobox', { name: 'Search this project' });
    fireEvent.change(box, { target: { value: 'o' } });
    await screen.findByRole('option', { name: /^Form/ });
    expect(screen.queryByRole('option', { name: /^Broken/ })).toBeNull();
    cleanup();

    // One project is enough, because the screen shows the open project only.
    open({ rights: { everywhere: [], projects: [{ project_id: 'p2', rights: ['build'] }] } });
    await heading('Things');
    expect(labels()).toContain('Broken');
  });

  it('asks for one project, or for what all projects share', () => {
    const see = (mine: MyRights | null) => {
      render(
        <RightsProvider mine={mine}>
          <Ask />
        </RightsProvider>,
      );
      const words = screen.getByText(/true|false/).textContent;
      cleanup();
      return words;
    };
    expect(see({ everywhere: ['look'], projects: [{ project_id: 'p1', rights: ['build'] }] })).toBe(
      'true false false true',
    );
    // A right for one project says nothing about what all projects share.
    expect(see({ everywhere: [], projects: [{ project_id: 'p1', rights: ['manage'] }] })).toBe(
      'false false false false',
    );
    // Nobody knows: nothing is left out, and the engine says why it refuses.
    expect(see(null)).toBe('true true true true');
  });
});

describe('another screen', () => {
  it('keeps the focus when its heading is put in place of another one', async () => {
    const router = open();
    await act(() => router.navigate('/late'));
    expect(document.activeElement).toBe(await heading('Loading'));
    const loaded = await heading('Loaded');
    await waitFor(() => expect(document.activeElement).toBe(loaded));
  });

  it('leaves the focus where the user has put it while the screen loads', async () => {
    const router = open();
    await act(() => router.navigate('/late'));
    const box = screen.getByRole('combobox', { name: 'Search this project' });
    act(() => box.focus());
    await heading('Loaded');
    expect(document.activeElement).toBe(box);
  });

  it('gets the focus and the window title', async () => {
    open();
    fireEvent.click(screen.getByRole('link', { name: 'Form' }));
    expect(document.activeElement).toBe(await heading('Form'));
    expect(document.title).toBe('Form - Nx FineTuningApp');
  });

  it('that fails leaves the menu working', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    open({ at: '/broken' });
    expect(await screen.findByText(/This screen has stopped/)).toBeTruthy();
    fireEvent.click(screen.getByRole('link', { name: 'Things' }));
    expect(await heading('Things')).toBeTruthy();
  });

  it('is not needed at the start: the app opens with the first entry of the menu', async () => {
    open({ at: '/' });
    expect(await heading('Form')).toBeTruthy();
    expect(document.title).toBe('Form - Nx FineTuningApp');
  });

  it('that does not exist says so', async () => {
    open({ at: '/nowhere' });
    expect(await screen.findByText('There is no such screen')).toBeTruthy();
  });

  it('opens only after a question when something is not saved', async () => {
    const router = open({ at: '/things/form' });
    fireEvent.change(screen.getByLabelText('Text'), { target: { value: 'typed' } });
    fireEvent.click(screen.getByRole('link', { name: 'Things' }));
    const question = await screen.findByRole('alertdialog', { name: 'Discard your changes?' });
    fireEvent.click(within(question).getByRole('button', { name: 'Keep editing' }));
    expect(router.state.location.pathname).toBe('/things/form');
    expect((screen.getByLabelText('Text') as HTMLInputElement).value).toBe('typed');

    fireEvent.click(screen.getByRole('link', { name: 'Things' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }));
    expect(await heading('Things')).toBeTruthy();
    expect(screen.queryByRole('alertdialog')).toBeNull();
    // The question comes again the next time.
    fireEvent.click(screen.getByRole('link', { name: 'Form' }));
    await heading('Form');
    fireEvent.change(screen.getByLabelText('Text'), { target: { value: 'again' } });
    fireEvent.change(screen.getByLabelText('Project'), { target: { value: 'p2' } });
    expect(await screen.findByRole('alertdialog')).toBeTruthy();
  });
});

describe('the open project', () => {
  it('is the first one, then the last one that was open', async () => {
    open();
    expect(screen.getByText('Things of p1')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Project'), { target: { value: 'p2' } });
    expect(await screen.findByText('Things of p2')).toBeTruthy();
    cleanup();
    open();
    expect(screen.getByText('Things of p2')).toBeTruthy();
  });

  it('is known before a screen starts, so that no screen starts twice', () => {
    const nothing = () => undefined;
    const projects = { status: 'loading', since: Date.now(), cancel: nothing, reload: nothing };
    open({ projects: projects as Loadable<readonly ProjectChoice[]> });
    expect(screen.getByText('Loading the projects')).toBeTruthy();
    expect(screen.queryByRole('heading', { level: 1 })).toBeNull();
  });

  it('gives the screen a fresh start, so that nothing of the old one stays', async () => {
    open();
    fireEvent.change(screen.getByLabelText('Notes'), { target: { value: 'about p1' } });
    fireEvent.change(screen.getByLabelText('Project'), { target: { value: 'p2' } });
    await screen.findByText('Things of p2');
    expect((screen.getByLabelText('Notes') as HTMLInputElement).value).toBe('');
  });

  it('follows a link into another project', async () => {
    open({ at: '/things?project=p2' });
    expect(screen.getByText('Things of p2')).toBeTruthy();
    await waitFor(() => {
      expect((screen.getByLabelText('Project') as HTMLSelectElement).value).toBe('p2');
    });
  });

  it('is not an archived one, unless a link leads there', async () => {
    open();
    expect(screen.queryByRole('option', { name: /Old/ })).toBeNull();
    cleanup();
    open({ at: '/things?project=p3' });
    expect(await screen.findByRole('option', { name: 'Sample: Old (archived)' })).toBeTruthy();
  });
});

describe('the search box', () => {
  const type = (text: string) => {
    const box = screen.getByRole('combobox', { name: 'Search this project' });
    fireEvent.focus(box);
    fireEvent.change(box, { target: { value: text } });
    return box;
  };

  it('finds screens and what the modules offer, with the keyboard', async () => {
    const search = vi.fn(async (query: string) => [
      { kind: 'Thing', label: `<b>${query}</b>`, path: '/things/form' },
    ]);
    const router = open({ search });
    const box = type('thing');
    expect(await screen.findByText('2 found')).toBeTruthy();
    expect(search).toHaveBeenCalledWith('thing', expect.objectContaining({ projectId: 'p1' }));
    const options = screen.getAllByRole('option', { selected: true });
    expect(options.at(-1)?.textContent).toBe('Things');
    fireEvent.keyDown(box, { key: 'ArrowDown' });
    const second = document.getElementById(box.getAttribute('aria-activedescendant') ?? '');
    // Markup in a name is shown as text.
    expect(second?.textContent).toBe('<b>thing</b>');
    fireEvent.keyDown(box, { key: 'Enter' });
    await waitFor(() => expect(router.state.location.pathname).toBe('/things/form'));
    expect((box as HTMLInputElement).value).toBe('');
  });

  it('says when nothing is found, and which part did not answer', async () => {
    open({
      search: async () => {
        throw { status: 503, code: 'x.y', detail: 'The index is busy.', next_step: 'Wait.' };
      },
    });
    type('zzz');
    expect(await screen.findByText('Nothing found for “zzz”')).toBeTruthy();
    expect(screen.getByText(/Not everything was searched.*things: The index is busy/)).toBeTruthy();
  });

  it('never shows the answer to an older question', async () => {
    const answers = new Map<string, (hits: SearchHit[]) => void>();
    const signals = new Map<string, AbortSignal>();
    open({
      search: (query, { signal }) => {
        signals.set(query, signal);
        return new Promise((resolve) => answers.set(query, resolve));
      },
    });
    type('first');
    await waitFor(() => expect(answers.has('first')).toBe(true));
    type('second');
    await waitFor(() => expect(answers.has('second')).toBe(true));
    expect(signals.get('first')?.aborted).toBe(true);
    await act(async () => {
      answers.get('second')?.([{ kind: 'Thing', label: 'new', path: '/a' }]);
      answers.get('first')?.([{ kind: 'Thing', label: 'old', path: '/b' }]);
    });
    expect(screen.getByText('new')).toBeTruthy();
    expect(screen.queryByText('old')).toBeNull();
  });

  it('takes the focus with Ctrl+K and gives it up with Escape', () => {
    open();
    fireEvent.keyDown(document.body, { key: 'k', ctrlKey: true });
    const box = screen.getByRole('combobox', { name: 'Search this project' });
    expect(document.activeElement).toBe(box);
    type('form');
    expect(box.getAttribute('aria-expanded')).toBe('true');
    fireEvent.keyDown(box, { key: 'Escape' });
    expect(box.getAttribute('aria-expanded')).toBe('false');
  });
});

describe('the jobs', () => {
  const job = (more: Partial<Job>): Job => ({
    id: 'j',
    kind: 'samples.run',
    title: 'Sample job',
    state: 'running',
    project_id: null,
    screen_path: null,
    done: null,
    total: null,
    note: null,
    seconds_left: null,
    seconds: 0,
    code: null,
    reason: null,
    next_step: null,
    can_pause: false,
    can_start_again: false,
    stopping: null,
    is_saved: true,
    created_at: '2026-12-25T09:00:00Z',
    started_at: null,
    finished_at: null,
    changed_at: '2026-12-25T09:00:00Z',
    ...more,
  });

  function tray(first: Job[], at = '/things') {
    const nothing: () => void = () => undefined;
    const now = { jobs: first, changed: nothing };
    const act = vi.fn<JobSource['act']>(async () => undefined);
    const listen = (callback: () => void) => {
      now.changed = callback;
      return () => undefined;
    };
    const find = async (id: string) => job({ id, title: 'Old import', state: 'succeeded' });
    const router = open({ at, jobs: { load: async () => now.jobs, find, listen, act } });
    return { now, act, router };
  }

  it('are read out when they end, and never while they only get further', async () => {
    const said: string[] = [];
    const live = '[aria-live], [role="status"], [role="alert"]';
    const watcher = new MutationObserver((changes) => {
      for (const { target } of changes) {
        const at = target instanceof Element ? target : target.parentElement;
        const region = at?.closest(live);
        if (region?.textContent) said.push(region.textContent);
      }
    });
    const { now } = tray([job({ id: 'a', title: 'Train', done: '1' }), job({ id: 'b' })]);
    await screen.findByRole('button', { name: 'Jobs: 2 active' });
    watcher.observe(document.body, { subtree: true, childList: true, characterData: true });
    for (let done = 2; done < 12; done += 1) {
      now.jobs = [job({ id: 'a', title: 'Train', done: `${done}` }), job({ id: 'b' })];
      await act(async () => now.changed());
    }
    expect(said).toEqual([]);
    now.jobs = [
      job({
        id: 'a',
        title: 'Train',
        state: 'failed',
        reason: 'No space.',
        next_step: 'Free some.',
      }),
      job({ id: 'b' }),
    ];
    await act(async () => now.changed());
    await waitFor(() => expect(said).toEqual(['“Train”: failed. No space. Free some.']));
    now.jobs = [job({ id: 'b', state: 'succeeded' })];
    await act(async () => now.changed());
    await waitFor(() => expect(said.at(-1)).toBe('“Sample job”: done.'));
    watcher.disconnect();
  });

  it('are counted in the bar, and listed with the active ones first', async () => {
    const { now } = tray([
      job({
        id: 'a',
        title: 'Import',
        state: 'failed',
        reason: 'No space.',
        next_step: 'Free some.',
      }),
      job({ id: 'b', title: 'Train', done: '300', total: '1200', screen_path: '/things' }),
    ]);
    fireEvent.click(await screen.findByRole('button', { name: 'Jobs: 1 active' }));
    const panel = screen.getByRole('dialog', { name: 'Jobs' });
    const items = within(panel).getAllByRole('listitem');
    expect(items[0]?.textContent).toContain('Train');
    expect(items[0]?.textContent).toContain('300 of 1,200');
    expect(items[1]?.textContent).toContain('No space. Free some.');
    now.jobs = [];
    act(() => now.changed());
    expect(await within(panel).findByText(/No job has run yet/)).toBeTruthy();
  });

  it('can be paused, and are stopped only after a question', async () => {
    const { act: acted } = tray([job({ can_pause: true })]);
    fireEvent.click(await screen.findByRole('button', { name: 'Jobs: 1 active' }));
    fireEvent.click(screen.getByRole('button', { name: 'Pause' }));
    await waitFor(() => expect(acted.mock.calls).toEqual([['j', 'pause']]));
    fireEvent.click(await screen.findByRole('button', { name: 'Stop' }));
    expect(acted).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Stop the job' }));
    await waitFor(() => expect(acted.mock.lastCall).toEqual(['j', 'cancel']));
  });

  it('open from a link, also when they ended long ago', async () => {
    const { router } = tray([job({})], '/things?project=p1&job=old');
    const panel = await screen.findByRole('dialog', { name: 'Jobs' });
    const names = async () =>
      (await within(panel).findAllByRole('listitem')).map((it) => it.textContent);
    await waitFor(async () => {
      expect(await names()).toEqual([
        expect.stringContaining('Old import'),
        expect.stringContaining('Sample job'),
      ]);
    });
    fireEvent.click(within(panel).getByRole('button', { name: /Close/ }));
    await waitFor(() => expect(router.state.location.search).toBe('?project=p1'));
    expect(screen.queryByRole('dialog', { name: 'Jobs' })).toBeNull();
  });

  it('say why a step was refused', async () => {
    const { act: acted } = tray([job({ state: 'failed', can_start_again: true })]);
    acted.mockRejectedValue({ code: 'x', detail: 'The disk is full.', next_step: 'Free some.' });
    fireEvent.click(await screen.findByRole('button', { name: 'Jobs' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Start again' }));
    expect(await screen.findByText('The disk is full.')).toBeTruthy();
  });
});

function Start() {
  return <EngineStart state={useEngineState()} />;
}

describe('the engine', () => {
  function bridge(first: EngineState) {
    let tell: (state: EngineState) => void = () => undefined;
    const retry = vi.fn(async () => undefined);
    window.nx = {
      request: vi.fn(),
      engine: {
        state: async () => first,
        onState: (listener) => {
          tell = listener;
          return () => undefined;
        },
        retry,
      },
    };
    return { tell: (state: EngineState) => act(() => tell(state)), retry };
  }

  it('says what it does while it starts, and what to do when it cannot', async () => {
    const { tell, retry } = bridge({
      status: 'starting',
      attempt: 0,
      progress: { step: 'Unpacking', done: 2, total: 9 },
    });
    render(<Start />);
    expect(await screen.findByText('Unpacking: 2 of 9')).toBeTruthy();
    tell({
      status: 'failed',
      attempt: 3,
      problem: {
        status: 503,
        code: 'engine.blocked',
        detail: 'A security program stopped the engine.',
        next_step: 'Allow it, then try again.',
        steps: ['Open the security program'],
      },
    });
    expect(screen.getByText('A security program stopped the engine.')).toBeTruthy();
    expect(screen.getByText('Open the security program')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /again/i }));
    expect(retry).toHaveBeenCalledOnce();
  });

  it('that starts again leaves the open screen as it is', () => {
    open({ engineState: { status: 'restarting', attempt: 1 } });
    expect(screen.getByText('The engine is starting again')).toBeTruthy();
    expect(screen.getByLabelText('Notes')).toBeTruthy();
  });
});

describe('saving a file that a screen has made', () => {
  const files = {
    choose: vi.fn(),
    fromDrop: vi.fn(),
    release: vi.fn(async () => undefined),
  };
  const content = new Blob(['a,b']);

  it('asks where, writes, and lets go of the place', async () => {
    const write = vi.fn(async (_id: string, _content: Uint8Array) => undefined);
    const chooseSave = vi.fn(async () => ({ id: 'h1', kind: 'save' as const, name: 'a.csv' }));
    window.nx = { request: vi.fn(), files: { ...files, chooseSave, write } as never };
    await expect(saveFile('a.csv', content)).resolves.toBe(true);
    expect(chooseSave).toHaveBeenCalledWith({
      suggestedName: 'a.csv',
      filters: [{ name: 'CSV', extensions: ['csv'] }],
    });
    expect(write.mock.calls.map(([id, bytes]) => [id, new TextDecoder().decode(bytes)])).toEqual([
      ['h1', 'a,b'],
    ]);
    expect(files.release).toHaveBeenCalledWith(['h1']);
  });

  it('is no error when the user changes their mind', async () => {
    window.nx = {
      request: vi.fn(),
      files: { ...files, chooseSave: vi.fn(async () => null), write: vi.fn() } as never,
    };
    await expect(saveFile('a.csv', content)).resolves.toBe(false);
  });
});
