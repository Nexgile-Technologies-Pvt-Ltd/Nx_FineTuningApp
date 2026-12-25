/** The app frame: menu, sample-data notice and the open screen. Owner: dev168 (epic E04). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { EmptyState, Load, SampleDataNotice, useRequest } from '@nexgile/ui';
import { useState } from 'react';
import {
  createHashRouter,
  NavLink,
  Outlet,
  RouterProvider,
  useParams,
  useSearchParams,
} from 'react-router';
import { engine } from './engine';
import type { Feature, FeatureRoute } from './feature';
import { allFeatures } from './features';

type Status = Schemas['CoreStatus'];

export function App() {
  const status = useRequest((signal) => unwrap(engine.GET('/api/v1/core/status', { signal })), []);
  return (
    <Load state={status} loadingLabel="Starting the engine">
      {(data) => <Frame status={data} />}
    </Load>
  );
}

function Frame({ status }: { status: Status }) {
  const [router] = useState(() => createRouter(status));
  return <RouterProvider router={router} />;
}

function createRouter(status: Status) {
  // A module that is switched off in its `module.toml` has no routes in the engine either.
  const on = new Set(status.modules.filter((it) => it.source === 'real').map((it) => it.name));
  const features = allFeatures.filter((feature) => on.has(feature.module));
  const routes = features.flatMap((feature) => feature.routes);
  const [home] = routes;
  return createHashRouter([
    {
      element: <Layout features={features} sampleDataFrom={status.sample_data_from} />,
      children: [
        { index: true, element: home ? <Screen route={home} /> : <Nothing /> },
        ...routes.map((route) => ({ path: route.path, element: <Screen route={route} /> })),
        { path: '*', element: <Nothing /> },
      ],
    },
  ]);
}

function Screen({ route }: { route: FeatureRoute }) {
  const params = useParams() as Record<string, string>;
  const [query] = useSearchParams();
  return <route.screen params={params} query={query} />;
}

function Layout({
  features,
  sampleDataFrom,
}: {
  features: readonly Feature[];
  sampleDataFrom: string[];
}) {
  const menu = features
    .flatMap((feature) => feature.menu ?? [])
    .sort((a, b) => (a.order ?? 50) - (b.order ?? 50));
  return (
    <>
      {sampleDataFrom.length > 0 && (
        <SampleDataNotice>
          These parts are not built yet and give made-up data: {sampleDataFrom.join(', ')}.
        </SampleDataNotice>
      )}
      <nav aria-label="Main">
        <ul>
          {menu.map((entry) => (
            <li key={entry.path}>
              <NavLink to={entry.path}>{entry.label}</NavLink>
            </li>
          ))}
        </ul>
      </nav>
      <main>
        <Outlet />
      </main>
    </>
  );
}

function Nothing() {
  return <EmptyState title="There is nothing here yet" />;
}
