/** The list of models with its filters (CAT-1). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  CheckboxField,
  type Column,
  DataTable,
  EmptyState,
  Load,
  Notice,
  PageHeader,
  PlaceLabel,
  plural,
  SearchField,
  SelectField,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { ChangesNotice } from './ChangesNotice';
import { RetestsNotice } from './RetestsNotice';
import {
  countryName,
  FilesLabel,
  formatDay,
  formatParameters,
  formatTokens,
  LicenceLabel,
  type ModelRow,
  RunsHereLabel,
} from './words';

const SIZES = {
  all: {},
  small: { max_parameters: 5_000_000_000 },
  medium: { min_parameters: 5_000_000_001, max_parameters: 20_000_000_000 },
  large: { min_parameters: 20_000_000_001 },
} as const;
type Size = keyof typeof SIZES;

type Kind = 'all' | 'open' | 'hosted' | 'imported';
const KINDS_OF: Record<Kind, ModelRow['kind'][] | null> = {
  all: null,
  open: ['open_weights', 'imported'],
  hosted: ['hosted'],
  imported: ['imported'],
};

const NO_FILTERS = {
  text: '',
  kind: 'all' as Kind,
  size: 'all' as Size,
  licence: '',
  origin: '',
  here: false,
};

const columns: Column<ModelRow>[] = [
  {
    id: 'name',
    header: 'Model',
    cell: (row) => row.name,
    sortValue: (row) => row.name,
    minWidth: 14,
    grow: 2,
  },
  {
    id: 'parameters',
    header: 'Parameters',
    cell: (row) => formatParameters(row.parameters),
    sortValue: (row) => row.parameters,
    align: 'end',
    minWidth: 8,
  },
  {
    id: 'context',
    header: 'Context length',
    cell: (row) => formatTokens(row.context_length),
    sortValue: (row) => row.context_length,
    align: 'end',
    minWidth: 9,
  },
  {
    id: 'licence',
    header: 'Licence',
    cell: (row) => <LicenceLabel name={row.licence} kind={row.licence_class} />,
    sortValue: (row) => row.licence,
    minWidth: 14,
    grow: 2,
  },
  {
    id: 'publisher',
    header: 'Publisher',
    cell: (row) => row.publisher ?? 'unknown',
    sortValue: (row) => row.publisher,
  },
  {
    id: 'origin',
    header: 'Origin',
    cell: (row) => countryName(row.origin_country),
    sortValue: (row) => countryName(row.origin_country),
  },
  {
    id: 'here',
    header: 'Runs here',
    cell: (row) => <RunsHereLabel result={row.runs_here.result} />,
    sortValue: (row) => ['yes', 'perhaps', 'unknown', 'no'].indexOf(row.runs_here.result),
    minWidth: 8,
  },
  {
    id: 'files',
    header: 'Files',
    cell: (row) => (row.files ? <FilesLabel state={row.files} /> : <PlaceLabel local={false} />),
    sortValue: (row) =>
      ['here', 'loading', 'paused', 'failed', 'damaged', 'not_here'].indexOf(row.files ?? ''),
    minWidth: 12,
  },
];

export function CatalogueScreen({ query }: Partial<ScreenProps>) {
  const projectId = query?.get('project') ?? undefined;
  const navigate = useNavigate();
  const [filters, setFilters] = useState({
    ...NO_FILTERS,
    kind: 'open' as Kind,
  });
  const [showBlocked, setShowBlocked] = useState(false);
  const set = (change: Partial<typeof NO_FILTERS>) => setFilters((old) => ({ ...old, ...change }));

  const facets = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/catalogue/facets', { signal })),
    [],
  );
  const models = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/models', {
          signal,
          params: {
            query: {
              text: filters.text,
              ...(KINDS_OF[filters.kind] ? { kind: KINDS_OF[filters.kind] } : {}),
              ...SIZES[filters.size],
              ...(filters.licence ? { licence: [filters.licence] } : {}),
              ...(filters.origin ? { origin: [filters.origin] } : {}),
              ...(projectId ? { project_id: projectId } : {}),
              runs_on_this_computer: filters.here,
              include_blocked: showBlocked,
            },
          },
        }),
      ),
    [filters, showBlocked, projectId],
  );
  // A model that arrives while the list is open. Its licence or origin can be new too.
  useLiveReload(['catalogue.models_changed'], () => {
    facets.reload();
    models.reload();
  });
  const choices = facets.status === 'ready' ? facets.data : { licences: [], origins: [] };
  const origins = useMemo(
    () =>
      choices.origins
        .map((code) => ({ value: code, label: countryName(code) }))
        .sort((a, b) => a.label.localeCompare(b.label)),
    [choices.origins],
  );

  return (
    <div className="nx-stack">
      <PageHeader
        title="Model catalogue"
        actions={
          <>
            <Button icon="download" onClick={() => navigate('/catalogue/import')}>
              Import a model
            </Button>
            <Button onClick={() => navigate('/catalogue/connections')}>Connections</Button>
            <Button onClick={() => navigate('/catalogue/rules')}>Rules for models</Button>
            <Button onClick={() => navigate('/catalogue/changes')}>Changes</Button>
            <Button onClick={() => navigate('/catalogue/retests')}>Tests of new models</Button>
          </>
        }
      >
        The models you can tune, distil from or use as a judge, and what their terms allow.
      </PageHeader>
      <ChangesNotice />
      <RetestsNotice />
      <Toolbar label="Filters">
        <SearchField
          label="Search models"
          placeholder="Search models"
          value={filters.text}
          onChange={(text) => set({ text })}
        />
        <SelectField<Kind>
          label="Kind"
          value={filters.kind}
          onChange={(kind) => set({ kind })}
          options={[
            { value: 'open', label: 'Open weights' },
            { value: 'hosted', label: 'Runs at its provider' },
            { value: 'imported', label: 'Imported by you' },
            { value: 'all', label: 'All kinds' },
          ]}
        />
        <SelectField<Size>
          label="Size"
          value={filters.size}
          onChange={(size) => set({ size })}
          options={[
            { value: 'all', label: 'All sizes' },
            { value: 'small', label: 'Up to 5 billion parameters' },
            { value: 'medium', label: '5 to 20 billion parameters' },
            { value: 'large', label: 'Over 20 billion parameters' },
          ]}
        />
        <SelectField<string>
          label="Licence"
          value={filters.licence}
          onChange={(licence) => set({ licence })}
          options={[
            { value: '', label: 'All licences' },
            ...choices.licences.map((name) => ({ value: name, label: name })),
          ]}
        />
        <SelectField<string>
          label="Country of origin"
          value={filters.origin}
          onChange={(origin) => set({ origin })}
          options={[{ value: '', label: 'All countries' }, ...origins]}
        />
        <CheckboxField
          label="Runs on this computer"
          checked={filters.here}
          onChange={(here) => set({ here })}
        />
      </Toolbar>
      <Load state={models} loadingLabel="Loading models">
        {(list) => (
          <>
            {list.blocked_count > 0 && (
              <Notice
                tone="info"
                title={`${plural(list.blocked_count, 'model is', 'models are')} blocked by a rule.`}
                action={
                  <Button size="small" onClick={() => setShowBlocked((old) => !old)}>
                    {showBlocked ? 'Hide blocked models' : 'Show blocked models'}
                  </Button>
                }
              />
            )}
            <DataTable
              label="Models"
              columns={[
                ...columns,
                ...(list.items.some((row) => row.retires_on) ? [SWITCHED_OFF] : []),
                ...(showBlocked ? [BLOCKED] : []),
              ]}
              rows={list.items}
              rowId={(row) => row.id}
              onOpenRow={(row) =>
                navigate(
                  `/catalogue/models/${encodeURIComponent(row.id)}${projectId ? `?project=${projectId}` : ''}`,
                )
              }
              defaultSort={{ column: 'name', direction: 'ascending' }}
              whenEmpty={
                <EmptyState
                  title="No model matches these filters"
                  action={<Button onClick={() => setFilters(NO_FILTERS)}>Clear the filters</Button>}
                >
                  A model whose size, licence or origin is unknown never matches a filter on it.
                </EmptyState>
              }
            />
            <p className="nx-hint">
              {plural(list.items.length, 'model', 'models')}. This list was made on{' '}
              {formatDay(list.released_on)}. It works without a network.
            </p>
          </>
        )}
      </Load>
    </div>
  );
}

/** Only a provider switches a model off, so most lists have no such day. */
const SWITCHED_OFF: Column<ModelRow> = {
  id: 'retires',
  header: 'Switched off on',
  cell: (row) => formatDay(row.retires_on),
  sortValue: (row) => row.retires_on,
  minWidth: 9,
};

const BLOCKED: Column<ModelRow> = {
  id: 'blocked',
  header: 'Blocked because',
  cell: (row) => row.blocked_because ?? '',
  minWidth: 16,
  grow: 3,
};
