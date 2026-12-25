/** The app frame: menu, project, search, jobs and the open screen. Owner: dev168 (epic E04). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  EmptyState,
  ErrorState,
  Load,
  type Loadable,
  LoadingState,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { ChartServicesProvider } from '@nexgile/ui/charts';
import { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import {
  createHashRouter,
  type RouteObject,
  RouterProvider,
  useNavigate,
  useParams,
  useRouteError,
  useSearchParams,
} from 'react-router';
import type { EngineState } from '../../preload/contract';
import { engine } from './engine';
import { EngineStart, useEngineState } from './engine-state';
import type { Feature, FeatureRoute } from './feature';
import { allFeatures } from './features';
import type { JobSource } from './JobTray';
import { engineJobs } from './jobs';
import { Layout } from './Layout';
import { OpenPathsContext } from './open-paths';
import { useProjectList } from './project-list';
import { OpenProjectProvider, type ProjectChoice, useOpenProject } from './projects';
import { type MyRights, RightsProvider, useMyRights } from './rights';
import { SettingsScreen } from './SettingsScreen';
import { saveFile } from './save-file';
import { menuEntries } from './SideMenu';
import { startTheme } from './theme';
import { WorkspaceProblem } from './WorkspaceProblem';
import './frame.css';

startTheme();

type Status = Schemas['CoreStatus'];

const CHART_SERVICES = { saveFile };

export function App() {
  const state = useEngineState();
  const [started, setStarted] = useState(state.status === 'ready');
  if (!started && state.status === 'ready') setStarted(true);
  return started ? <Started engineState={state} /> : <EngineStart state={state} />;
}

function Started({ engineState }: { engineState: EngineState }) {
  const status = useRequest((signal) => unwrap(engine.GET('/api/v1/core/status', { signal })), []);
  const { reload } = status;
  const wasReady = useRef(true);
  useEffect(() => {
    const ready = engineState.status === 'ready';
    // After an update, the engine may come back with other modules.
    if (ready && !wasReady.current) reload();
    wasReady.current = ready;
  }, [engineState.status, reload]);
  if (status.status !== 'ready') {
    return (
      <main className="app-start">
        <Load state={status} loadingLabel="Starting the engine">
          {() => null}
        </Load>
      </main>
    );
  }
  const { workspace_problem: problem } = status.data;
  if (problem) {
    const Own = allFeatures.map((it) => it.problemScreens?.[problem.code]).find(Boolean);
    return Own ? (
      <Own onSolved={reload} />
    ) : (
      <WorkspaceProblem {...{ problem }} onSolved={reload} />
    );
  }
  return <Frame status={status.data} engineState={engineState} />;
}

/** What the frame needs while it is open. The router itself is made only once. */
interface FrameState {
  status: Status;
  engineState: EngineState;
  features: readonly Feature[];
  jobs: JobSource | null;
  projects: Loadable<readonly ProjectChoice[]> | null;
  /** Null when nobody knows. Then nothing is left out. */
  rights: MyRights | null;
}

const FrameContext = createContext<FrameState | null>(null);

function useFrame(): FrameState {
  const frame = useContext(FrameContext);
  if (!frame) throw new Error('This part belongs inside the app frame.');
  return frame;
}

function Frame({ status, engineState }: { status: Status; engineState: EngineState }) {
  // A module that is switched off in its `module.toml` has no routes in the engine either.
  const names = status.modules.filter((it) => it.source === 'real').map((it) => it.name);
  const key = names.join();
  const features = useMemo(() => {
    const on = new Set(key.split(','));
    // The screens of the app itself belong to no module of the engine.
    return allFeatures.filter((it) => it.module === 'desktop' || on.has(it.module));
  }, [key]);
  const router = useMemo(() => createHashRouter(frameRoutes(features)), [features]);
  const projects = useProjectList(names.includes('projects'));
  const mine = useMyRights();
  const [started, setStarted] = useState(false);
  if (!started && mine.status !== 'loading') setStarted(true);
  // Otherwise the menu and the buttons would grow in front of the user. Only at the start: later on
  // it would take away the screen that is open.
  if (!started && mine.status === 'loading') {
    return (
      <main className="app-start">
        <LoadingState label="Starting the engine" since={mine.since} onCancel={mine.cancel} />
      </main>
    );
  }
  const rights = mine.status === 'ready' ? mine.data : null;
  return (
    <FrameProvider state={{ status, engineState, features, jobs: engineJobs, projects, rights }}>
      <RouterProvider router={router} />
    </FrameProvider>
  );
}

/** Everything around the router. Tests use it with made-up modules. */
export function FrameProvider(props: { state: FrameState; children: React.ReactNode }) {
  const { features } = props.state;
  const paths = useMemo(
    () => new Set(features.flatMap((feature) => feature.routes.map((route) => route.path))),
    [features],
  );
  return (
    <FrameContext value={props.state}>
      <OpenPathsContext value={paths}>
        <RightsProvider mine={props.state.rights}>
          <OpenProjectProvider projects={props.state.projects}>
            <ChartServicesProvider services={CHART_SERVICES}>
              {props.children}
            </ChartServicesProvider>
          </OpenProjectProvider>
        </RightsProvider>
      </OpenPathsContext>
    </FrameContext>
  );
}

export function frameRoutes(features: readonly Feature[]): RouteObject[] {
  const routes = features.flatMap((feature) => feature.routes);
  // Until the home screen is there, the app opens with the first entry of the menu.
  const [first] = menuEntries(features);
  const home =
    routes.find((route) => route.path === '/') ??
    routes.find((route) => route.path === first?.path);
  const screens = routes.map((route) => ({
    path: route.path,
    handle: { title: route.title },
    element: <Screen route={route} />,
    errorElement: <ScreenFailed />,
  }));
  return [
    {
      element: <FrameLayout />,
      children: [
        ...screens,
        ...(home && home.path !== '/'
          ? [
              {
                index: true,
                handle: { title: home.title },
                element: <Screen route={home} />,
                errorElement: <ScreenFailed />,
              },
            ]
          : []),
        { path: '/settings', handle: { title: 'Settings' }, element: <Settings /> },
        { path: '*', handle: { title: 'Not found' }, element: <NotFound /> },
      ],
    },
  ];
}

function FrameLayout() {
  const { status, engineState, features, jobs } = useFrame();
  return (
    <Layout
      features={features}
      sampleDataFrom={status.sample_data_from}
      engineState={engineState}
      jobs={jobs}
    />
  );
}

function Settings() {
  const { status, features } = useFrame();
  return <SettingsScreen status={status} features={features} />;
}

function Screen({ route }: { route: FeatureRoute }) {
  const params = useParams() as Record<string, string>;
  const [query] = useSearchParams();
  const { projectId: last, projects, open } = useOpenProject();
  const asked = query.get('project');
  useEffect(() => {
    if (asked) open(asked);
  }, [asked, open]);
  // Nobody knows yet which project is open. A screen that starts now would start again in a moment.
  if (!asked && projects?.status === 'loading') {
    return <LoadingState label="Loading the projects" since={projects.since} />;
  }
  const projectId = asked ?? last;
  // Another project gives a new screen, so nothing of the old one stays in its state.
  return <route.screen key={projectId} params={params} query={query} projectId={projectId} />;
}

/** One broken screen must not take the menu and the other screens with it. */
function ScreenFailed() {
  const navigate = useNavigate();
  const error = useRouteError();
  const problem = {
    ...toProblem(error),
    detail: 'This screen has stopped because of a mistake in the app.',
    next_step: 'Your saved data is not affected. Open the screen again.',
  };
  return <ErrorState problem={problem} onRetry={() => void navigate(0)} />;
}

function NotFound() {
  const navigate = useNavigate();
  return (
    <EmptyState
      title="There is no such screen"
      action={<Button onClick={() => void navigate('/')}>Go to the start</Button>}
    >
      The part of the app that this link belongs to may be switched off.
    </EmptyState>
  );
}
