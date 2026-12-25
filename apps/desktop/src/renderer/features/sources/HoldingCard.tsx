import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  Dialog,
  ErrorState,
  Form,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  type Problem,
  SelectField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { documentsWords } from './GroupDecisions';
import { type Holding, heldAddress } from './held';

type Source = Schemas['SourceInfo'];
type Changes = Partial<Schemas['HoldingChange']>;

/** Some documents or new versions of this source wait for a decision. */
export function HeldNotice({ source }: { source: Source }) {
  if (source.held === 0) return null;
  return (
    <Notice
      tone="warn"
      title={`${documentsWords(source.held)} of this source ${source.held === 1 ? 'is' : 'are'} held back, because the change is unusual.`}
      action={<Link to={heldAddress(source.project_id)}>Look and decide</Link>}
    >
      Nothing uses them until somebody releases them. Earlier versions stay in use.
    </Notice>
  );
}

/** What counts as unusual at a source, and who is approved there (SRC-10). */
export function HoldingCard({ source }: { source: Source }) {
  const [open, setOpen] = useState<'limits' | 'people' | 'types' | null>(null);
  const close = () => setOpen(null);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/connections/{source_id}/holding', {
          params: { path: { source_id: source.id } },
          signal,
        }),
      ),
    // Each sync can change what is normal.
    [source.id, source.last_sync?.finished_at, source.held],
  );
  async function change(changes: Changes) {
    await unwrap(
      engine.PATCH('/api/v1/sources/connections/{source_id}/holding', {
        params: { path: { source_id: source.id } },
        body: changes as Schemas['HoldingChange'],
      }),
    );
    state.reload();
  }
  return (
    <Card
      title="Unusual changes"
      actions={
        <Button size="small" icon="edit" onClick={() => setOpen('limits')}>
          Change the limits
        </Button>
      }
    >
      <p>
        The app holds back changes that are not normal here, so that nobody can bring bad documents
        into a model without a person seeing them.
      </p>
      <Load state={state} loadingLabel="Loading what is normal here">
        {(holding) => (
          <>
            {holding.is_first ? (
              <Notice tone="info" title="The app does not know yet what is normal here.">
                The next sync brings in all files. The app takes the people and the types of files
                that it finds as normal. Look at both lists after it.
              </Notice>
            ) : null}
            <KeyValueList
              items={[
                {
                  label: 'Many changes at once',
                  value: holding.check_volume
                    ? `More than ${documentsWords(holding.limit_now)} in 24 hours${holding.volume_limit === null ? ', set by the app' : ''}`
                    : 'Not checked',
                },
                { label: 'A usual day with changes', value: usualWords(holding) },
                {
                  label: 'Approved people',
                  value: (
                    <span className="nx-row">
                      {peopleLine(holding)}
                      <Button size="small" onClick={() => setOpen('people')}>
                        Show the people
                      </Button>
                    </span>
                  ),
                },
                {
                  label: 'Known types',
                  value: (
                    <span className="nx-row">
                      {holding.check_types
                        ? holding.types.map(({ label }) => label).join(', ') || 'None yet'
                        : 'Not checked'}
                      <Button size="small" onClick={() => setOpen('types')}>
                        Show the types
                      </Button>
                    </span>
                  ),
                },
                {
                  label: 'Little of the earlier text is left',
                  value: holding.check_rewrites
                    ? `Less than ${formatShare(holding.least_left)}`
                    : 'Not checked',
                },
              ]}
            />
            <Dialog open={open === 'limits'} title="What is unusual here" onClose={close}>
              <LimitsForm
                holding={holding}
                onCancel={close}
                onSave={async (changes) => {
                  await change(changes);
                  close();
                  announce('The limits are saved. They count from the next sync on.');
                }}
              />
            </Dialog>
            <Dialog open={open === 'people'} title="Who may change files here" onClose={close}>
              <Known
                about="people"
                approved={holding.people.map(({ key, name }) => ({ id: key, name }))}
                others={holding.other_people.map(({ key, name }) => ({ id: key, name }))}
                onAdd={(id) =>
                  change({ add_people: holding.other_people.filter(({ key }) => key === id) })
                }
                onRemove={(id) => change({ remove_people: [id] })}
              />
            </Dialog>
            <Dialog open={open === 'types'} title="Which types are normal here" onClose={close}>
              <Known
                about="types"
                approved={holding.types.map(({ media_type: id, label: name }) => ({ id, name }))}
                others={holding.other_types.map(({ media_type: id, label: name }) => ({
                  id,
                  name,
                }))}
                onAdd={(id) => change({ add_types: [id] })}
                onRemove={(id) => change({ remove_types: [id] })}
              />
            </Dialog>
          </>
        )}
      </Load>
    </Card>
  );
}

function usualWords({ days, usual, busiest }: Holding): string {
  if (days === 0) return 'Not known yet';
  return `${documentsWords(Math.round(usual))}. The busiest of ${plural(days, 'day', 'days')} had ${formatNumber(busiest)}`;
}

function peopleLine({ check_people, is_checking_people, people }: Holding): string {
  if (is_checking_people) return plural(people.length, 'person', 'people');
  return check_people === false
    ? 'Not checked'
    : 'Not checked, because this source has not said who changes its files';
}

interface LimitValues {
  people: string;
  types: boolean;
  volume: string;
  limit: string;
  rewrites: boolean;
}

function LimitsForm(props: {
  holding: Holding;
  onSave: (changes: Changes) => Promise<void>;
  onCancel: () => void;
}) {
  const { holding, onSave, onCancel } = props;
  const { check_people, check_volume, volume_limit } = holding;
  const form = useForm<LimitValues>({
    initial: {
      people: check_people === null ? 'automatic' : check_people ? 'on' : 'off',
      types: holding.check_types,
      volume: !check_volume ? 'off' : volume_limit === null ? 'automatic' : 'own',
      limit: String(volume_limit ?? holding.limit_now),
      rewrites: holding.check_rewrites,
    },
    validate: ({ volume, limit }) => ({
      limit: volume === 'own' && !isCount(limit) ? 'Write a whole number, for example 50.' : null,
    }),
    onSubmit: ({ people, types, volume, limit, rewrites }) =>
      onSave({
        check_people: people === 'automatic' ? null : people === 'on',
        check_types: types,
        check_volume: volume !== 'off',
        volume_limit: volume === 'own' ? parseNumber(limit) : null,
        check_rewrites: rewrites,
      }),
  });
  return (
    <Form form={form} submitLabel="Save the limits" onCancel={onCancel}>
      <SelectField
        label="Many changes at once"
        hint="When a sync goes over the limit, everything that it brings waits as one batch."
        {...form.field('volume')}
        options={[
          { value: 'automatic', label: 'The app sets the limit from the usual days' },
          { value: 'own', label: 'My own limit' },
          { value: 'off', label: 'Do not check this' },
        ]}
      />
      {form.values.volume === 'own' && (
        <NumberField label="New and changed documents in 24 hours" {...form.field('limit')} />
      )}
      <SelectField
        label="Changes by somebody who is not approved"
        hint="When this is on and the source does not say who changed a file, the file is held back too."
        {...form.field('people')}
        options={[
          { value: 'automatic', label: 'Hold back, if this source says who it was' },
          { value: 'on', label: 'Always hold back' },
          { value: 'off', label: 'Do not check this' },
        ]}
      />
      <CheckboxField label="Hold back files of a new type" {...form.check('types')} />
      <CheckboxField
        label={`Hold back a new version when less than ${formatShare(holding.least_left)} of the earlier text is left`}
        hint="The app reads the new version first. The earlier one stays in use."
        {...form.check('rewrites')}
      />
      <p>It counts from the next sync on, and it is noted in the activity log.</p>
    </Form>
  );
}

function isCount(text: string): boolean {
  const number = parseNumber(text);
  return number !== null && Number.isInteger(number) && number >= 0 && number <= 1_000_000;
}

const WORDS = {
  people: {
    note: 'Files that somebody else changes are held back. Taking a name off this list changes nothing about the documents that are here already.',
    approved: 'Approved',
    none: 'Nobody is approved yet.',
    others: 'Not approved. Their files were held back',
  },
  types: {
    note: 'Files of another type are held back.',
    approved: 'Normal here',
    none: 'No type is known yet.',
    others: 'Not normal here. Such files were held back',
  },
};

/** A list of people or types, and those that were held back and can be added. */
function Known(props: {
  about: keyof typeof WORDS;
  approved: { id: string; name: string }[];
  others: { id: string; name: string }[];
  onAdd: (id: string) => Promise<void>;
  onRemove: (id: string) => Promise<void>;
}) {
  const { approved, others } = props;
  const words = WORDS[props.about];
  const [problem, setProblem] = useState<Problem | null>(null);
  async function run(call: Promise<void>) {
    setProblem(null);
    try {
      await call;
    } catch (error) {
      setProblem(toProblem(error));
    }
  }
  const line = (
    { id, name }: { id: string; name: string },
    action: string,
    change: (id: string) => Promise<void>,
  ) => (
    <li key={id}>
      <span className="nx-row">
        <span dir="auto">{name}</span>
        <Button size="small" aria-label={`${action}: ${name}`} onClick={() => void run(change(id))}>
          {action}
        </Button>
      </span>
    </li>
  );
  return (
    <div className="nx-stack">
      <p>{words.note}</p>
      {problem && <ErrorState problem={problem} compact />}
      <h3>{words.approved}</h3>
      {approved.length > 0 ? (
        <ul className="sources-known">
          {approved.map((one) => line(one, 'Take off', props.onRemove))}
        </ul>
      ) : (
        <p>{words.none}</p>
      )}
      {others.length > 0 && (
        <>
          <h3>{words.others}</h3>
          <ul className="sources-known">
            {others.map((one) => line(one, 'Approve', props.onAdd))}
          </ul>
        </>
      )}
    </div>
  );
}
