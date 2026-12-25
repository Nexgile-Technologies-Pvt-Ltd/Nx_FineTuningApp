import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  ConfirmDialog,
  EmptyState,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  PageHeader,
  PlaceLabel,
  plural,
  RadioField,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { documentsWords } from './GroupDecisions';
import { NoProject, projectOf } from './project';
import {
  comparisonAddress,
  groupWords,
  loadReaders,
  READER_WORDS,
  type Reader,
  type Readers,
} from './readers';

/** What can read documents, what each reader does not do, and the server of the company. */
export function ReadersScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  return projectId ? <AllReaders projectId={projectId} /> : <NoProject />;
}

function AllReaders({ projectId }: { projectId: string }) {
  const state = useRequest(loadReaders, []);
  const project = `project=${encodeURIComponent(projectId)}`;
  return (
    <div className="nx-stack">
      <PageHeader title="Readers" trail={<Link to={`/sources?${project}`}>Sources</Link>}>
        A reader turns a file into text. On the page of a source you choose which one reads each
        type of file.
      </PageHeader>
      <Load state={state} loadingLabel="Loading the readers">
        {(known) => (
          <>
            {known.readers.map((reader) => (
              <ReaderCard
                key={reader.kind}
                reader={reader}
                known={known}
                reload={state.status === 'loading' ? () => {} : state.reload}
              />
            ))}
          </>
        )}
      </Load>
      <EarlierComparisons projectId={projectId} />
    </div>
  );
}

function ReaderCard(props: { reader: Reader; known: Readers; reload: () => void }) {
  const { reader, known, reload } = props;
  return (
    <Card title={reader.label}>
      <div className="nx-row">
        {reader.is_ready ? (
          <StatusLabel tone="good">Ready</StatusLabel>
        ) : (
          <StatusLabel tone="quiet">Not ready</StatusLabel>
        )}
        <PlaceLabel local={reader.works_offline} />
      </div>
      <p>{reader.summary}</p>
      {reader.not_ready && <p>{reader.not_ready}</p>}
      <KeyValueList items={[{ label: 'Reads', value: groupWords(reader.reads, known) }]} />
      <Lines title="What it does not do" lines={reader.gaps} />
      <Lines title="What stops working in the app" lines={reader.stops_working} />
      {!reader.works_offline && <Server known={known} onChanged={reload} />}
    </Card>
  );
}

function Lines({ title, lines }: { title: string; lines: readonly string[] }) {
  if (lines.length === 0) return null;
  return (
    <div>
      <h3>{title}</h3>
      <ul>
        {lines.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </div>
  );
}

function Server({ known, onChanged }: { known: Readers; onChanged: () => void }) {
  const [open, setOpen] = useState<'change' | 'off' | null>(null);
  const { server } = known;
  if (!server || open === 'change') {
    return (
      <ServerForm
        address={server?.address ?? ''}
        isInside={server?.is_inside ?? true}
        onCancel={server ? () => setOpen(null) : undefined}
        onSaved={() => {
          setOpen(null);
          onChanged();
        }}
      />
    );
  }
  return (
    <>
      <KeyValueList
        items={[
          { label: 'Address', value: <span dir="ltr">{server.address}</span> },
          { label: 'Where', value: server.is_inside ? 'In our own network' : 'On the internet' },
          { label: 'Version', value: `Apache Tika ${server.version}` },
          {
            label: 'Confirmed',
            value: `${server.confirmed_by}, ${formatDateTime(server.confirmed_at)}`,
          },
          {
            label: 'Used by',
            value:
              server.source_count === 0
                ? 'No source yet'
                : plural(server.source_count, 'source', 'sources'),
          },
        ]}
      />
      <div className="nx-row">
        <Button icon="edit" onClick={() => setOpen('change')}>
          Change the server
        </Button>
        <Button onClick={() => setOpen('off')}>Turn off</Button>
      </div>
      <ConfirmDialog
        open={open === 'off'}
        title="Turn the Tika server off?"
        confirmLabel="Turn off"
        danger
        onClose={() => setOpen(null)}
        onConfirm={async () => {
          await unwrap(engine.DELETE('/api/v1/sources/readers/server'));
          setOpen(null);
          onChanged();
        }}
      >
        <p>
          The app sends nothing to it any more. New files of the sources that use it wait until
          those sources have another reader. Documents that were read already stay as they are.
        </p>
      </ConfirmDialog>
    </>
  );
}

function ServerForm(props: {
  address: string;
  isInside: boolean;
  onSaved: () => void;
  onCancel: (() => void) | undefined;
}) {
  const { onSaved, onCancel } = props;
  const form = useForm({
    initial: {
      address: props.address,
      place: props.isInside ? 'inside' : 'internet',
      confirmed: false,
    },
    validate: ({ address, confirmed }) => ({
      address: /^https?:\/\/[^/\s]+/i.test(address.trim())
        ? null
        : 'Enter the address, for example https://tika.company.example.',
      confirmed: confirmed ? null : 'Nothing is sent before you say yes to it.',
    }),
    onSubmit: async ({ address, place, confirmed }) => {
      await unwrap(
        engine.PUT('/api/v1/sources/readers/server', {
          body: { address: address.trim(), is_inside: place === 'inside', confirmed },
        }),
      );
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Use this server" {...(onCancel ? { onCancel } : {})}>
      <TextField
        label="Address of the Tika server"
        hint="For example https://tika.company.example or http://tika:9998. The app has no sign-in for it, so let only your own computers reach it."
        {...form.field('address')}
      />
      <RadioField
        label="Where is it?"
        value={form.values.place}
        onChange={(value) => form.set('place', value)}
        options={[
          { value: 'inside', label: 'In our own network' },
          { value: 'internet', label: 'On the internet' },
        ]}
      />
      <CheckboxField
        label="Send whole documents to this server"
        hint="It gets every file of the sources that use it, with everything in them. The name of the file and its source are not sent. The activity log keeps who confirmed it."
        {...form.check('confirmed')}
      />
    </Form>
  );
}

function EarlierComparisons({ projectId }: { projectId: string }) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/comparisons', {
          params: { query: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  const documents = `/sources/documents?project=${encodeURIComponent(projectId)}`;
  return (
    <Card
      title="Compare two readers"
      actions={<Link to={documents}>Choose documents to compare</Link>}
    >
      <p>
        Mark up to 10 of your own documents in the list of documents, and choose “Compare readers”.
        The app reads them with two readers and shows both texts side by side. The documents do not
        change.
      </p>
      <Load
        state={state}
        loadingLabel="Loading earlier comparisons"
        isEmpty={(found) => found.length === 0}
        whenEmpty={<EmptyState title="No comparison yet" />}
      >
        {(found) => (
          <ul>
            {found.map((one) => (
              <li key={one.id}>
                <Link to={comparisonAddress(projectId, one.id)}>
                  {one.readers.map((kind) => READER_WORDS[kind]).join(' and ')},{' '}
                  {documentsWords(one.documents.length)}, {formatDateTime(one.made_at)}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Load>
    </Card>
  );
}
