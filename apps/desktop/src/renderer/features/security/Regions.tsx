/** Part of "Keys and regions": where the data of a team server may be (NFR-12). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  Notice,
  StatusLabel,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { purposeWords } from './words';

type Protection = Schemas['ProtectionView'];
type Part = Schemas['ServerPartView'];
type Place = Schemas['DataPlaceView'];
interface Props {
  now: Protection;
  onChanged: () => void;
}

const listed = (text: string) =>
  text
    .split(/[\s,;]+/)
    .map((one) => one.toLowerCase())
    .filter(Boolean);

function regionOf(row: Part | Place) {
  if (!row.region) return 'Not known';
  return row.is_known ? `${row.region} (from its address)` : row.region;
}

export function RegionsCard({ now, onChanged }: Props) {
  const [changing, setChanging] = useState(false);
  const columns: Array<Column<Part>> = [
    { id: 'title', header: 'Part', cell: (row) => row.title, minWidth: 8, grow: 1 },
    { id: 'address', header: 'Address', cell: (row) => row.address, minWidth: 12, grow: 2 },
    { id: 'region', header: 'Region', cell: regionOf, minWidth: 12, grow: 1 },
  ];
  return (
    <Card
      title="Where the data stays"
      actions={<Button onClick={() => setChanging(true)}>Change the regions</Button>}
    >
      <div className="nx-stack">
        {now.regions.length > 0 ? (
          <p>
            Data stays in <strong>{now.regions.join(', ')}</strong>. The app refuses every model,
            training server and other address that is somewhere else, also when somebody has allowed
            it.
          </p>
        ) : (
          <p>No region is chosen, so data may go to every address that somebody has allowed.</p>
        )}
        <DataTable
          label="Where the parts of this server are"
          layout="fit"
          rows={now.parts}
          rowId={(row) => row.id}
          columns={columns}
          whenEmpty={null}
        />
      </div>
      <Dialog
        open={changing}
        size="large"
        title="Where may the data be?"
        onClose={() => setChanging(false)}
      >
        <RegionsForm
          now={now}
          onCancel={() => setChanging(false)}
          onSaved={() => {
            setChanging(false);
            onChanged();
          }}
        />
      </Dialog>
    </Card>
  );
}

function RegionsForm(props: { now: Protection; onSaved: () => void; onCancel: () => void }) {
  const { regions, parts } = props.now;
  // Only an admin can know this, because the address does not say it.
  const asked = parts.filter((one) => !one.is_known);
  const form = useForm({
    initial: {
      regions: regions.join(', '),
      ...Object.fromEntries(asked.map((one) => [one.id, one.region ?? ''])),
    } as Record<string, string> & { regions: string },
    validate: (values) => {
      const chosen = listed(values.regions);
      if (chosen.length === 0) return {};
      return Object.fromEntries(
        asked.map((one) => {
          const region = (values[one.id] ?? '').trim().toLowerCase();
          if (!region) return [one.id, 'Enter the region.'];
          return [one.id, chosen.includes(region) ? null : 'This is not one of the regions above.'];
        }),
      );
    },
    onSubmit: async (values) => {
      const body = {
        regions: listed(values.regions),
        parts: Object.fromEntries(
          asked
            .map((one) => [one.id, (values[one.id] ?? '').trim()] as const)
            .filter(([, region]) => region),
        ),
      };
      await unwrap(engine.PUT('/api/v1/security/protection/regions', { body }));
      props.onSaved();
    },
  });
  const emptied = regions.length > 0 && listed(form.values.regions).length === 0;
  return (
    <Form form={form} submitLabel="Save" onCancel={props.onCancel}>
      <TextField
        label="Regions"
        placeholder="eu-central-1, germanywestcentral"
        hint="As your cloud writes them, with a comma between two. For your own computers any name is fine, for example berlin."
        {...form.field('regions')}
      />
      {emptied && (
        <Notice tone="warn" title="Without a region, data may go everywhere.">
          Then only the list of allowed addresses limits where the app sends data.
        </Notice>
      )}
      {asked.map((one) => (
        <TextField
          key={one.id}
          label={`${one.title}: which region?`}
          hint={one.address}
          {...form.field(one.id)}
        />
      ))}
      <p className="nx-hint">
        The app cannot check what you enter here. It reads the region only from the addresses of
        AWS, Azure and Google Cloud.
      </p>
    </Form>
  );
}

export function PlacesCard({ now, onChanged }: Props) {
  const [placing, setPlacing] = useState<Place | null>(null);
  const columns: Array<Column<Place>> = [
    {
      id: 'host',
      header: 'Address',
      cell: (row) => (
        <>
          {row.port === 443 ? row.host : `${row.host}:${row.port}`} <br />
          <small>{purposeWords(row.purpose)}</small>
        </>
      ),
      minWidth: 14,
      grow: 2,
    },
    { id: 'region', header: 'Region', cell: regionOf, minWidth: 12, grow: 1 },
    {
      id: 'state',
      header: 'State',
      cell: (row) =>
        row.region && now.regions.includes(row.region) ? (
          <StatusLabel tone="good">Allowed</StatusLabel>
        ) : (
          <StatusLabel tone="bad">Refused</StatusLabel>
        ),
      minWidth: 8,
    },
    {
      id: 'change',
      header: 'Change',
      cell: (row) =>
        !row.is_known &&
        !row.managed && (
          <Button
            size="small"
            aria-label={`Say where it is: ${row.host}`}
            onClick={() => setPlacing(row)}
          >
            Say where it is
          </Button>
        ),
      minWidth: 9,
    },
  ];
  return (
    <Card title="Addresses that get data">
      <DataTable
        label="Addresses that get data"
        layout="fit"
        rows={now.places}
        rowId={(row) => row.rule_id}
        columns={columns}
        whenEmpty={
          <EmptyState title="No address gets data">
            When somebody allows one for models, training or results, it appears here.
          </EmptyState>
        }
      />
      <Dialog
        open={placing !== null}
        title={`Where is ${placing?.host ?? ''}?`}
        onClose={() => setPlacing(null)}
      >
        {placing && (
          <PlaceForm
            place={placing}
            onCancel={() => setPlacing(null)}
            onSaved={() => {
              setPlacing(null);
              onChanged();
            }}
          />
        )}
      </Dialog>
    </Card>
  );
}

function PlaceForm(props: { place: Place; onSaved: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { region: props.place.region ?? '' },
    onSubmit: async ({ region }) => {
      const params = { path: { rule_id: props.place.rule_id } };
      const body = { region: region.trim() || null };
      await unwrap(engine.PUT('/api/v1/security/protection/places/{rule_id}', { params, body }));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save" onCancel={props.onCancel}>
      <TextField
        label="Region"
        hint="Its name does not say it, and the app cannot check it. Leave this empty if you do not know."
        {...form.field('region')}
      />
    </Form>
  );
}
