import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  Form,
  Load,
  PageHeader,
  type Problem,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { AccountSignIn } from './AccountSignIn';
import { AllowAddresses, closedAddresses } from './AllowAddresses';
import { changeSource } from './requests';
import { accountOf } from './remote';

type Source = Schemas['SourceInfo'];
type Place = Schemas['PlaceInfo'];

/** Which library, bucket or folder of a source is read (SRC-1). */
export function PlaceScreen({ params }: ScreenProps) {
  const sourceId = params['sourceId'] ?? '';
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/connections/{source_id}', {
          params: { path: { source_id: sourceId } },
          signal,
        }),
      ),
    [sourceId],
  );
  return (
    <Load state={state} loadingLabel="Loading the source">
      {(source) => (
        <div className="nx-stack">
          <PageHeader
            title={`Place in “${source.name}”`}
            trail={
              <Link to={`/sources/connections/${source.id}?project=${source.project_id}`}>
                {source.name}
              </Link>
            }
          >
            Choose what this source reads. A smaller place is quicker, and keeps out what the model
            does not need.
          </PageHeader>
          <PlacesWhenReady
            source={source}
            onAllowed={() => state.status === 'ready' && state.reload()}
          />
        </div>
      )}
    </Load>
  );
}

/** First the addresses, then the sign-in, and only then a question to the source. */
function PlacesWhenReady({ source, onAllowed }: { source: Source; onAllowed: () => void }) {
  if (closedAddresses(source).length > 0) {
    return <AllowAddresses source={source} onAllowed={onAllowed} />;
  }
  const account = accountOf(source);
  if (!account) return <Places source={source} />;
  return (
    <AccountSignIn sourceId={source.id} account={account}>
      <Places source={source} />
    </AccountSignIn>
  );
}

function Places({ source }: { source: Source }) {
  const navigate = useNavigate();
  const [trail, setTrail] = useState<Place[]>([]);
  const [search, setSearch] = useState('');
  const [problem, setProblem] = useState<Problem | null>(null);
  const [saving, setSaving] = useState('');
  const [chosen, setChosen] = useState<Source | null>(null);
  const here = trail.at(-1);
  // A space is read as a whole.
  const canOpen = source.kind !== 'confluence';
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/connections/{source_id}/places', {
          params: {
            path: { source_id: source.id },
            query: here ? { inside: here.id } : { search },
          },
          signal,
        }),
      ),
    [source.id, here?.id, search],
  );

  const goOn = () =>
    void navigate(`/sources/connections/${source.id}/scope?project=${source.project_id}`);

  async function choose(place: Place, above: Place[]) {
    setProblem(null);
    setSaving(place.id);
    try {
      // A site is part of the way there, and not of the place that is read.
      const names = [...above, place].filter(({ settings }) => settings).map(({ name }) => name);
      const saved = await changeSource(source.id, {
        settings: { ...place.settings, place: names.join(' / ') },
      });
      if (closedAddresses(saved).length > 0) setChosen(saved);
      else goOn();
    } catch (error) {
      setProblem(toProblem(error));
      setSaving('');
    }
  }

  const columns: Array<Column<Place>> = [
    { id: 'name', header: 'Name', cell: (row) => row.name, minWidth: 16, grow: 3 },
    { id: 'kind', header: 'Kind', cell: (row) => KIND_WORDS[row.kind], minWidth: 7 },
    {
      id: 'choose',
      header: 'Action',
      cell: (row) => (
        <span className="nx-row">
          {canOpen && (
            <Button
              size="small"
              aria-label={`Open “${row.name}”`}
              onClick={() => setTrail([...trail, row])}
            >
              Open
            </Button>
          )}
          {row.settings && (
            <Button
              size="small"
              busy={saving === row.id}
              aria-label={`Read “${row.name}”`}
              onClick={() => void choose(row, trail)}
            >
              Read this one
            </Button>
          )}
        </span>
      ),
      minWidth: 14,
    },
  ];

  // A bucket in another region is at another address.
  if (chosen) return <AllowAddresses source={chosen} onAllowed={goOn} />;

  return (
    <Card title={here ? here.name : source.kind_label}>
      <div className="nx-stack">
        {trail.length > 0 && (
          <nav aria-label="The way to this place" className="nx-row">
            <Button size="small" onClick={() => setTrail([])}>
              Start
            </Button>
            {trail.slice(0, -1).map((place, index) => (
              <Button
                key={place.id}
                size="small"
                onClick={() => setTrail(trail.slice(0, index + 1))}
              >
                {place.name}
              </Button>
            ))}
            {here?.settings && (
              <Button
                size="small"
                variant="primary"
                busy={saving === here.id}
                onClick={() => void choose(here, trail.slice(0, -1))}
              >
                Read all of “{here.name}”
              </Button>
            )}
          </nav>
        )}
        {!here && <Search kind={source.kind} onSearch={setSearch} />}
        {problem && <ErrorState problem={problem} compact />}
        <Load
          state={state}
          loadingLabel="Asking the source"
          isEmpty={(places) => places.length === 0}
          whenEmpty={
            <EmptyState title={here ? 'There is no folder in here' : 'Nothing was found'}>
              {here ? 'Read the whole place, or go back.' : 'Try another address or name.'}
            </EmptyState>
          }
        >
          {(places) => (
            <DataTable
              label="Places"
              layout="fit"
              columns={columns}
              rows={places}
              rowId={(row) => row.id}
              {...(canOpen && { onOpenRow: (row: Place) => setTrail([...trail, row]) })}
            />
          )}
        </Load>
      </div>
    </Card>
  );
}

const KIND_WORDS: Record<Place['kind'], string> = {
  drive: 'Drive',
  site: 'Site',
  library: 'Library',
  folder: 'Folder',
  bucket: 'Bucket',
  container: 'Container',
  share: 'Share',
  space: 'Space',
};

function Search(props: { kind: string; onSearch: (text: string) => void }) {
  const form = useForm({
    initial: { search: '' },
    onSubmit: async ({ search }) => props.onSearch(search.trim()),
  });
  if (props.kind !== 'sharepoint') return null;
  return (
    <Form form={form} submitLabel="Look">
      <TextField
        label="Another site"
        optional
        hint="Its address. Its name works only when your administrator allowed the app to search all sites."
        {...form.field('search')}
      />
    </Form>
  );
}
