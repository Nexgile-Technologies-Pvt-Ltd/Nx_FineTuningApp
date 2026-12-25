/** The app frame: menu, sample-data notice and the open screen. Owner: dev168 (epic E04). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { EmptyState, Load, SampleDataNotice, useRequest } from '@nexgile/ui';
import { useState } from 'react';
import { createHashRouter, NavLink, Outlet, RouterProvider } from 'react-router';
import { engine } from './engine';
import { screens } from './features';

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

interface Entry {
  name: string;
  label: string;
}

function createRouter(status: Status) {
  const entries = status.modules
    .flatMap(({ name, menu }) => (menu && screens.has(name) ? [{ ...menu, name }] : []))
    .sort((a, b) => a.order - b.order);
  const Home = screens.get(entries[0]?.name ?? '') ?? Nothing;
  return createHashRouter([
    {
      element: <Layout entries={entries} sampleDataFrom={status.sample_data_from} />,
      children: [
        { index: true, element: <Home /> },
        ...entries.map(({ name }) => {
          const Screen = screens.get(name) ?? Nothing;
          return { path: `${name}/*`, element: <Screen /> };
        }),
      ],
    },
  ]);
}

function Layout({ entries, sampleDataFrom }: { entries: Entry[]; sampleDataFrom: string[] }) {
  return (
    <>
      {sampleDataFrom.length > 0 && (
        <SampleDataNotice>
          These parts are not built yet and give made-up data: {sampleDataFrom.join(', ')}.
        </SampleDataNotice>
      )}
      <nav aria-label="Main">
        <ul>
          {entries.map((entry) => (
            <li key={entry.name}>
              <NavLink to={`/${entry.name}`}>{entry.label}</NavLink>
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
