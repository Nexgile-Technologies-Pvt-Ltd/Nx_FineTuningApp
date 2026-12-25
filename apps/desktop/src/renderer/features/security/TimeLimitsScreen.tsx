/**
 * How long data stays (ADM-10): time limits, what goes next, what a person has to decide, legal holds, and the
 * certificates of what was deleted. Which rule wins and what a hold protects is decided in the engine.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  NumberField,
  parseNumber,
  SelectField,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { Certificates } from './Certificates';
import { LegalHolds } from './LegalHolds';
import { useProjectNames } from './projects';
import { useMe } from './rights';
import { SecurityFrame } from './SecurityFrame';
import { DATA_KINDS, dayOf, whyProblem } from './words';

type Retention = Schemas['RetentionView'];
type Limit = Schemas['TimeLimitView'];
type Question = Schemas['DeletionQuestionView'];
type Kind = Schemas['DataKind'];
type Group = Schemas['ComingGroupView'];
type Coming = Group['items'][number];

/** The rules, the holds and what goes next depend on each other, so after a change everything loads again. */
export function TimeLimitsScreen() {
  const [round, setRound] = useState(0);
  const changed = () => setRound((before) => before + 1);
  const me = useMe();
  return (
    <SecurityFrame active="/security/time-limits" me={me}>
      <Rules key={`rules ${round}`} onChanged={changed} />
      <WhatGoesNext key={`next ${round}`} />
      <LegalHolds key={`holds ${round}`} peopleSignIn={me.peopleSignIn} onChanged={changed} />
      <Certificates />
    </SecurityFrame>
  );
}

// -- the rules and the questions ------------------------------------------------------------------------ //

function Rules({ onChanged }: { onChanged: () => void }) {
  const retention = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/retention', { signal })),
    [],
  );
  const [setting, setSetting] = useState(false);
  const ready = retention.status === 'ready' ? retention.data : null;
  return (
    <>
      {ready?.questions
        .filter((one) => one.is_open)
        .map((one) => (
          <Decide key={one.id} question={one} onDone={onChanged} />
        ))}
      <Card
        title="How long data stays"
        actions={
          <Button
            icon="add"
            blockedReason={ready ? null : 'The rules are still loading.'}
            onClick={() => setSetting(true)}
          >
            Set a time limit
          </Button>
        }
      >
        <Load state={retention} loadingLabel="Loading the time limits">
          {(found) => <LimitList found={found} onChanged={onChanged} />}
        </Load>
        <Dialog
          open={setting}
          size="large"
          title="Set a time limit"
          onClose={() => setSetting(false)}
        >
          {ready && (
            <LimitForm
              kinds={ready.kinds}
              onCancel={() => setSetting(false)}
              onSaved={() => {
                setSetting(false);
                onChanged();
              }}
            />
          )}
        </Dialog>
      </Card>
    </>
  );
}

function Decide({ question, onDone }: { question: Question; onDone: () => void }) {
  const [choice, setChoice] = useState<'delete' | 'keep' | null>(null);
  const { nameOf } = useProjectNames();
  const what =
    question.about === 'law'
      ? `the ${DATA_KINDS[question.kind].toLowerCase()} of ${
          question.project_id ? `“${nameOf(question.project_id)}”` : 'no project'
        }`
      : `“${question.object_name}”`;
  const form = useForm({
    initial: { why: '' },
    validate: ({ why }) => ({ why: whyProblem(why) }),
    onSubmit: async ({ why }) => {
      if (!choice) return;
      const params = { path: { question_id: question.id } };
      const body = { choice, why: why.trim() };
      await unwrap(
        engine.POST('/api/v1/security/retention/questions/{question_id}', { params, body }),
      );
      onDone();
    },
  });
  return (
    <Notice tone="warn" title={`Somebody has to decide about ${what}.`}>
      <div className="nx-stack">
        <p>{question.reason}</p>
        {question.choice === 'keep' && question.decided_at && (
          <p>
            {question.decided_by} decided to keep it on {dayOf(question.decided_at)}: {question.why}
          </p>
        )}
        <p>Until then it stays.</p>
        <div className="nx-row">
          <Button aria-label={`Delete ${what}`} onClick={() => setChoice('delete')}>
            Delete
          </Button>
          <Button aria-label={`Keep ${what}`} onClick={() => setChoice('keep')}>
            Keep
          </Button>
        </div>
      </div>
      <Dialog
        open={choice !== null}
        title={choice === 'keep' ? `Keep ${what}` : `Delete ${what}`}
        onClose={() => setChoice(null)}
      >
        <Form
          form={form}
          submitLabel={choice === 'keep' ? 'Keep it' : 'Delete it with the next round'}
          onCancel={() => setChoice(null)}
        >
          <p>
            {choice === 'keep'
              ? question.about === 'law'
                ? 'You say that the rule which keeps it is stronger than the law that you entered. Ask your lawyers first.'
                : 'The app asks again in 90 days.'
              : 'Nobody can bring it back. What needs it can stop working.'}
          </p>
          <TextField
            label="Why?"
            hint="It is in the activity log and in the certificate."
            maxLength={300}
            {...form.field('why')}
          />
        </Form>
      </Dialog>
    </Notice>
  );
}

const inDays = (days: number) => (days === 1 ? '1 day' : `${formatNumber(days)} days`);

function LimitList({ found, onChanged }: { found: Retention; onChanged: () => void }) {
  const { nameOf } = useProjectNames();
  const [removing, setRemoving] = useState<Limit | null>(null);
  const missing = found.kinds.filter((one) => !one.can_end).map((one) => DATA_KINDS[one.kind]);
  const titleOf = (row: Limit) =>
    `${DATA_KINDS[row.kind]}, ${row.project_id ? nameOf(row.project_id) : 'every project'}`;
  const columns: Array<Column<Limit>> = [
    { id: 'kind', header: 'Data', cell: (row) => DATA_KINDS[row.kind], minWidth: 9, grow: 1 },
    {
      id: 'project',
      header: 'Project',
      cell: (row) => (row.project_id ? nameOf(row.project_id) : 'Every project'),
      minWidth: 9,
      grow: 1,
    },
    {
      id: 'days',
      header: 'Stays',
      cell: (row) => (row.is_law ? `${inDays(row.days)}, by law` : inDays(row.days)),
      minWidth: 9,
    },
    { id: 'why', header: 'Why', cell: (row) => row.why, minWidth: 11, grow: 2 },
    {
      id: 'counts',
      header: 'Counts',
      cell: (row) => {
        if (row.until_at) return `Until ${dayOf(row.until_at)}`;
        const waits = Date.parse(row.from_at) > Date.now();
        return waits ? `From ${dayOf(row.from_at)}` : 'Now';
      },
      minWidth: 8,
    },
    {
      id: 'remove',
      header: 'Change',
      cell: (row) =>
        !row.until_at && (
          <Button
            size="small"
            aria-label={`Remove the limit for ${titleOf(row)}`}
            onClick={() => setRemoving(row)}
          >
            Remove
          </Button>
        ),
      minWidth: 7,
    },
  ];
  return (
    <div className="nx-stack">
      <p>
        Without a time limit, everything stays. When two limits fit, the longer one wins. If a law
        demands that something goes earlier, a person decides. The app looks once a day, next{' '}
        {formatDateTime(found.next_round_at)}.
      </p>
      <DataTable
        label="How long data stays"
        layout="fit"
        rows={found.limits}
        rowId={(row) => row.id}
        columns={columns}
        whenEmpty={
          <EmptyState title="Everything stays">
            Set a time limit, and the app deletes what is older and writes a certificate.
          </EmptyState>
        }
      />
      {missing.length > 0 && (
        <p>No part of the app can delete these by a time limit yet: {missing.join(', ')}.</p>
      )}
      <ConfirmDialog
        open={removing !== null}
        title={`Remove the limit for ${removing ? titleOf(removing) : ''}?`}
        confirmLabel="Remove"
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          if (!removing) return;
          const params = { path: { limit_id: removing.id } };
          await unwrap(engine.DELETE('/api/v1/security/retention/limits/{limit_id}', { params }));
          onChanged();
        }}
      >
        It counts for 7 more days. After that a shorter limit can begin to count, or none, and then
        this data stays.
      </ConfirmDialog>
    </div>
  );
}

const EVERY = 'every';

function LimitForm(props: {
  kinds: Retention['kinds'];
  onSaved: () => void;
  onCancel: () => void;
}) {
  const kinds = props.kinds.filter((one) => one.can_end);
  const { all } = useProjectNames();
  const least = (kind: Kind) => kinds.find((one) => one.kind === kind)?.least_days ?? 1;
  const form = useForm({
    initial: {
      kind: kinds[0]?.kind ?? ('document' as Kind),
      project: EVERY,
      days: '',
      is_law: false,
      why: '',
    },
    validate: (values) => {
      const days = parseNumber(values.days);
      const from = least(values.kind);
      const fits = days !== null && Number.isInteger(days) && days >= from && days <= 36_500;
      return {
        days: fits ? null : `Enter a whole number from ${from} to 36,500.`,
        why: whyProblem(values.why),
      };
    },
    onSubmit: async (values) => {
      const body = {
        kind: values.kind,
        project_id: values.project === EVERY ? null : values.project,
        days: parseNumber(values.days) ?? 0,
        is_law: values.is_law,
        why: values.why.trim(),
      };
      await unwrap(engine.PUT('/api/v1/security/retention/limits', { body }));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Set the limit" onCancel={props.onCancel}>
      <SelectField
        label="Data"
        options={kinds.map((one) => ({ value: one.kind, label: DATA_KINDS[one.kind] }))}
        {...form.field('kind')}
      />
      <SelectField
        label="Project"
        options={[
          { value: EVERY, label: 'Every project' },
          ...all.map((one) => ({ value: one.id, label: one.name })),
        ]}
        {...form.field('project')}
      />
      <NumberField
        label="How long it stays"
        unit="days"
        hint={BEGINS[form.values.kind]}
        {...form.field('days')}
      />
      <CheckboxField
        label="A law demands that it is gone after this time"
        hint="When another limit keeps the same data longer, the app asks you which one counts."
        {...form.check('is_law')}
      />
      <TextField
        label="Why?"
        hint="For example the name of your policy. It is in each certificate."
        maxLength={300}
        {...form.field('why')}
      />
      <p>
        A limit that deletes something earlier than before begins to count after 7 days. Until then,
        “What goes next” already shows what will go.
      </p>
    </Form>
  );
}

const BEGINS: Partial<Record<Kind, string>> = {
  document:
    'From the day on which the app saw it for the last time where it comes from. An uploaded file: from its upload.',
  dataset: 'From the day on which the version was frozen.',
  log: 'The activity log goes in whole months. The days run from the end of the month.',
};

// -- what goes next ------------------------------------------------------------------------------------- //

type Row = Coming & { kind: Kind; project: string };

const SPANS = ['7', '30', '90', '366'].map((value) => ({
  value,
  label: value === '366' ? 'Next year' : `Next ${value} days`,
}));

function WhatGoesNext() {
  const [days, setDays] = useState('30');
  const coming = useRequest(
    (signal) => {
      const params = { query: { days: Number(days) } };
      return unwrap(engine.GET('/api/v1/security/retention/coming', { params, signal }));
    },
    [days],
  );
  const columns: Array<Column<Row>> = [
    { id: 'name', header: 'Name', cell: (row) => row.name, minWidth: 14, grow: 3 },
    { id: 'kind', header: 'Data', cell: (row) => DATA_KINDS[row.kind], minWidth: 8, grow: 1 },
    { id: 'project', header: 'Project', cell: (row) => row.project, minWidth: 8, grow: 1 },
    { id: 'on', header: 'Not before', cell: (row) => dayOf(row.on), minWidth: 8 },
    { id: 'state', header: 'What happens', cell: whatHappens, minWidth: 11 },
  ];
  return (
    <Card title="What goes next">
      <div className="nx-stack">
        <SelectField label="Show" options={SPANS} value={days} onChange={setDays} />
        <Load state={coming} loadingLabel="Looking what goes next">
          {(groups) => (
            <>
              <DataTable
                label="What goes next"
                layout="fit"
                rows={groups.flatMap((group) =>
                  group.items.map((item) => ({
                    ...item,
                    kind: group.kind,
                    project: group.project_name ?? 'No project',
                  })),
                )}
                rowId={(row) => `${row.kind} ${row.id}`}
                columns={columns}
                whenEmpty={<EmptyState title="Nothing goes in this time" />}
              />
              {groups
                .filter((group) => group.there_are_more)
                .map((group) => (
                  <p key={`${group.kind} ${group.project_id}`}>
                    There are more {DATA_KINDS[group.kind].toLowerCase()} in{' '}
                    {group.project_name ?? 'no project'}. This list shows the first{' '}
                    {formatNumber(group.items.length)}.
                  </p>
                ))}
            </>
          )}
        </Load>
      </div>
    </Card>
  );
}

function whatHappens(row: Row) {
  if (row.is_held) return <StatusLabel tone="quiet">Stays, legal hold</StatusLabel>;
  if (row.question_id) return <StatusLabel tone="warn">Stays, a person decides</StatusLabel>;
  return <StatusLabel tone="bad">Is deleted</StatusLabel>;
}
