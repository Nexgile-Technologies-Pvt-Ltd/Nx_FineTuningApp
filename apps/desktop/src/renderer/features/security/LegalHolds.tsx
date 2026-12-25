/** Legal holds (ADM-10): what nobody can delete until an admin ends the hold. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  Load,
  SelectField,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { useProjectNames } from './projects';
import { whyProblem } from './words';

type Hold = Schemas['LegalHoldView'];
type Kind = 'project' | 'document' | 'person';

const KINDS: Record<Kind, { title: string; short: string; explains: string }> = {
  project: {
    title: 'A project',
    short: 'Project',
    explains: 'Everything in it stays, and its entries in the activity log.',
  },
  document: {
    title: 'A document',
    short: 'Document',
    explains: 'The document stays in all its versions, and so does the project around it.',
  },
  person: {
    title: 'A person',
    short: 'Person',
    explains:
      'What they made or changed stays, with their entries in the activity log and the projects in which they worked.',
  },
};

export function LegalHolds(props: { peopleSignIn: boolean; onChanged: () => void }) {
  const holds = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/retention/holds', { signal })),
    [],
  );
  const [adding, setAdding] = useState(false);
  const [ending, setEnding] = useState<Hold | null>(null);
  const columns: Array<Column<Hold>> = [
    { id: 'name', header: 'On', cell: (row) => row.object_name, minWidth: 11, grow: 2 },
    {
      id: 'kind',
      header: 'Kind',
      cell: (row) => KINDS[row.kind as Kind].short,
      minWidth: 7,
    },
    { id: 'why', header: 'Why', cell: (row) => row.why, minWidth: 11, grow: 2 },
    {
      id: 'by',
      header: 'Since',
      cell: (row) => `${formatDateTime(row.made_at)}, ${row.made_by}`,
      minWidth: 11,
      grow: 1,
    },
    { id: 'state', header: 'State', cell: stateOf, minWidth: 12 },
    {
      id: 'end',
      header: 'Change',
      cell: (row) =>
        !row.ended_at && (
          <Button
            size="small"
            aria-label={`End the hold on ${row.object_name}`}
            onClick={() => setEnding(row)}
          >
            End
          </Button>
        ),
      minWidth: 6,
    },
  ];
  return (
    <Card
      title="Legal holds"
      actions={
        <Button icon="add" onClick={() => setAdding(true)}>
          Add a legal hold
        </Button>
      }
    >
      <Load state={holds} loadingLabel="Loading the legal holds">
        {(found) => (
          <div className="nx-stack">
            <p>
              Nobody can delete what a hold protects, on any page and by no time limit. That holds
              for the app. Whoever runs this computer or the database can still delete files without
              it.
            </p>
            <DataTable
              label="Legal holds"
              layout="fit"
              rows={found}
              rowId={(row) => row.id}
              columns={columns}
              whenEmpty={
                <EmptyState title="Nothing is under a hold">
                  Add one when a court or an authority asks you to keep something.
                </EmptyState>
              }
            />
          </div>
        )}
      </Load>
      <Dialog open={adding} size="large" title="Add a legal hold" onClose={() => setAdding(false)}>
        <HoldForm
          peopleSignIn={props.peopleSignIn}
          onCancel={() => setAdding(false)}
          onSaved={props.onChanged}
        />
      </Dialog>
      <Dialog
        open={ending !== null}
        title={`End the hold on “${ending?.object_name ?? ''}”?`}
        onClose={() => setEnding(null)}
      >
        {ending && (
          <EndForm hold={ending} onCancel={() => setEnding(null)} onSaved={props.onChanged} />
        )}
      </Dialog>
    </Card>
  );
}

function stateOf(hold: Hold) {
  if (!hold.protects_until) return <StatusLabel tone="good">Protects</StatusLabel>;
  if (Date.parse(hold.protects_until) > Date.now()) {
    return (
      <StatusLabel tone="warn">
        Ended, protects until {formatDateTime(hold.protects_until)}
      </StatusLabel>
    );
  }
  return <StatusLabel tone="quiet">Ended by {hold.ended_by}</StatusLabel>;
}

interface FormProps {
  onSaved: () => void;
  onCancel: () => void;
}

function EndForm({ hold, onSaved, onCancel }: FormProps & { hold: Hold }) {
  const form = useForm({
    initial: { why: '' },
    validate: ({ why }) => ({ why: whyProblem(why) }),
    onSubmit: async ({ why }) => {
      const params = { path: { hold_id: hold.id } };
      const body = { why: why.trim() };
      await unwrap(engine.POST('/api/v1/security/retention/holds/{hold_id}/end', { params, body }));
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="End the hold" onCancel={onCancel}>
      <p>
        It still protects for 7 days, and an alert goes out, so that somebody can object. After that
        the time limits count again, and older data goes.
      </p>
      <TextField
        label="Why does it end?"
        hint="It is in the activity log and in the alert."
        maxLength={300}
        {...form.field('why')}
      />
    </Form>
  );
}

function HoldForm({ peopleSignIn, onSaved, onCancel }: FormProps & { peopleSignIn: boolean }) {
  const { all } = useProjectNames();
  const form = useForm({
    initial: { kind: 'project' as Kind, project: '', object: '', why: '' },
    validate: (values) => ({
      project: values.kind === 'person' || values.project ? null : 'Choose the project.',
      object: values.kind === 'project' || values.object ? null : `Choose the ${values.kind}.`,
      why: whyProblem(values.why),
    }),
    onSubmit: async ({ kind, project, object, why }) => {
      const body = { kind, object_id: kind === 'project' ? project : object, why: why.trim() };
      await unwrap(engine.POST('/api/v1/security/retention/holds', { body }));
      onSaved();
    },
  });
  const { kind, project } = form.values;
  const kinds = (Object.keys(KINDS) as Kind[]).filter((one) => peopleSignIn || one !== 'person');
  const empty = () => form.set('object', '');
  const ofKind = form.field('kind');
  const ofProject = form.field('project');
  return (
    <Form form={form} submitLabel="Add the hold" onCancel={onCancel}>
      <SelectField
        label="On what?"
        hint={KINDS[kind].explains}
        options={kinds.map((value) => ({ value, label: KINDS[value].title }))}
        {...ofKind}
        onChange={(value) => {
          ofKind.onChange(value);
          empty();
        }}
      />
      {kind !== 'person' && (
        <SelectField
          label="Project"
          placeholder="Choose a project"
          options={all.map((one) => ({ value: one.id, label: one.name }))}
          {...ofProject}
          onChange={(value) => {
            ofProject.onChange(value);
            empty();
          }}
        />
      )}
      {kind === 'document' && project && (
        <Choice label="Document" find={documentsOf(project)} {...form.field('object')} />
      )}
      {kind === 'person' && <Choice label="Person" find={people} {...form.field('object')} />}
      <TextField
        label="Why?"
        hint="For example the number of the case. It is in the activity log."
        maxLength={300}
        {...form.field('why')}
      />
    </Form>
  );
}

type Found = Array<{ value: string; label: string }>;
type Find = { key: string; run: (text: string, signal: AbortSignal) => Promise<Found> };

const documentsOf = (project_id: string): Find => ({
  key: project_id,
  run: async (text, signal) => {
    const params = { query: { project_id, text } };
    const found = await unwrap(
      engine.GET('/api/v1/security/retention/documents', { params, signal }),
    );
    return found.map((one) => ({ value: one.id, label: one.path }));
  },
});

const people: Find = {
  key: 'people',
  run: async (text, signal) => {
    const params = { query: { search: text } };
    const found = await unwrap(engine.GET('/api/v1/security/people', { params, signal }));
    return found.people.map((one) => ({ value: one.id, label: one.name }));
  },
};

/** A list that a text makes shorter, for things of which there can be thousands. */
function Choice(props: {
  label: string;
  find: Find;
  value: string;
  onChange: (value: string) => void;
  error?: string | null;
}) {
  const { label, find, ...field } = props;
  const [text, setText] = useState('');
  const found = useRequest((signal) => find.run(text.trim(), signal), [find.key, text.trim()]);
  return (
    <>
      <TextField
        label={`Find the ${label.toLowerCase()}`}
        optional
        hint="A part of the name. The list shows the first 20."
        value={text}
        onChange={(value) => {
          setText(value);
          field.onChange('');
        }}
      />
      <Load state={found} loadingLabel="Searching">
        {(options) =>
          options.length > 0 ? (
            <SelectField
              label={label}
              placeholder={`Choose a ${label.toLowerCase()}`}
              options={options}
              {...field}
            />
          ) : (
            <p role="status">Nothing has this in its name.</p>
          )
        }
      </Load>
    </>
  );
}
