/** Every route that a script can use, made from the routes of this version of the app. */
import { unwrap } from '@nexgile/api-client';
import {
  DataTable,
  EmptyState,
  Load,
  Notice,
  plural,
  SearchField,
  SelectField,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { ApiFrame } from './ApiFrame';
import { type Description, type Route, routesOf } from './reference';

const ALL = 'all';

export function useDescription() {
  return useRequest(
    async (signal) =>
      (await unwrap(engine.GET('/api/v1/api/reference', { signal }))) as unknown as Description,
    [],
  );
}

export function ReferenceScreen() {
  const description = useDescription();
  return (
    <ApiFrame active="/api/reference">
      <Load state={description} loadingLabel="Reading the routes of the app">
        {(whole) => <Routes description={whole} />}
      </Load>
    </ApiFrame>
  );
}

function Routes({ description }: { description: Description }) {
  const navigate = useNavigate();
  const [words, setWords] = useState('');
  const [part, setPart] = useState(ALL);
  const routes = useMemo(() => routesOf(description), [description]);
  const parts = useMemo(
    () => [...new Set(routes.map((route) => route.part))].sort((a, b) => a.localeCompare(b)),
    [routes],
  );
  const shown = useMemo(() => {
    const wanted = words.toLowerCase().split(/\s+/).filter(Boolean);
    return routes.filter((route) => {
      const text = `${route.method} ${route.path} ${route.does} ${route.part}`.toLowerCase();
      return (part === ALL || route.part === part) && wanted.every((word) => text.includes(word));
    });
  }, [routes, words, part]);
  return (
    <>
      <Toolbar label="Filters">
        <SearchField
          label="Find a route"
          placeholder="Find a route"
          value={words}
          onChange={setWords}
        />
        <SelectField
          label="Part of the app"
          value={part}
          onChange={setPart}
          options={[
            { value: ALL, label: 'Every part' },
            ...parts.map((name) => ({ value: name, label: name })),
          ]}
        />
      </Toolbar>
      <Notice tone="info" title={plural(shown.length, 'route', 'routes')}>
        This list is made from the app itself, so it fits the version that you have.
      </Notice>
      <DataTable
        label="Routes"
        rows={shown}
        rowId={(route) => route.id}
        onOpenRow={(route) => navigate(`/api/reference/${route.id}`)}
        defaultSort={{ column: 'part', direction: 'ascending' }}
        whenEmpty={<EmptyState title="No route fits">Search for another word.</EmptyState>}
        columns={[
          {
            id: 'does',
            header: 'What it does',
            cell: (route) => route.does,
            grow: 4,
            sortValue: (route: Route) => route.does,
          },
          {
            id: 'call',
            header: 'Call',
            cell: (route) => (
              <code>
                {route.method} {route.path}
              </code>
            ),
            grow: 4,
            sortValue: (route: Route) => route.path,
          },
          {
            id: 'part',
            header: 'Part of the app',
            cell: (route) => route.part,
            grow: 1,
            sortValue: (route: Route) => route.part,
          },
        ]}
      />
    </>
  );
}
