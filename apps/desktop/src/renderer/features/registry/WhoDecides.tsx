/** Who may approve in a project, and who stands in while an approver is away (REG-5). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  SelectField,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { endOfDay, localDate } from './dates';

type Approvers = Schemas['ApproversView'];
type StandIn = Schemas['StandInView'];

const LONGEST_DAYS = 90;

export function WhoDecides({ projectId }: { projectId: string }) {
  const approvers = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/projects/{project_id}/approvers', {
          params: { path: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  return (
    <Load state={approvers} loadingLabel="Loading who may approve">
      {(loaded) => (loaded.is_team ? <Loaded projectId={projectId} loaded={loaded} /> : null)}
    </Load>
  );
}

function Loaded({ projectId, loaded }: { projectId: string; loaded: Approvers }) {
  const [all, setAll] = useState(loaded);
  const [naming, setNaming] = useState(false);
  const [ending, setEnding] = useState<StandIn | null>(null);
  const names = all.people.filter((it) => it.is_approver && !it.is_shared).map((it) => it.name);
  const free = all.people.filter((it) => !it.is_approver && !it.is_shared);
  const columns: ReadonlyArray<Column<StandIn>> = [
    { id: 'name', header: 'Stands in', cell: (row) => row.name, minWidth: 10 },
    { id: 'until', header: 'Until', cell: (row) => formatDateTime(row.until), minWidth: 10 },
    {
      id: 'why',
      header: 'Why',
      cell: (row) => `${row.reason} (${row.named_by}, ${formatDateTime(row.named_at)})`,
      minWidth: 18,
      grow: 3,
    },
    ...(all.can_name
      ? [
          {
            id: 'end',
            header: 'Change',
            cell: (row: StandIn) => (
              <Button size="small" aria-label={`End: ${row.name}`} onClick={() => setEnding(row)}>
                End it
              </Button>
            ),
          },
        ]
      : []),
  ];
  return (
    <Card
      title="Who may approve"
      actions={
        all.can_name && (
          <Button
            blockedReason={
              free.length ? undefined : 'The app knows nobody else in this project yet.'
            }
            onClick={() => setNaming(true)}
          >
            Name somebody who stands in
          </Button>
        )
      }
    >
      <p>
        Nobody approves their own work: whoever trained a version, or changed its dataset or its
        tests, needs another person. An account that several people use cannot approve.
      </p>
      <KeyValueList
        items={[
          {
            label: 'Approvers',
            value: names.length
              ? new Intl.ListFormat('en').format(names)
              : 'The app cannot name them. Somebody with the role Approver may decide.',
          },
        ]}
      />
      <DataTable
        label="People who stand in"
        layout="fit"
        columns={columns}
        rows={all.stand_ins}
        rowId={(row) => row.id}
        whenEmpty={
          <EmptyState title="Nobody stands in at the moment">
            When an approver is away, an approver or an admin can name somebody for that time.
          </EmptyState>
        }
      />
      {naming && (
        <NameDialog
          projectId={projectId}
          people={free}
          onNamed={(next) => {
            setAll(next);
            setNaming(false);
          }}
          onClose={() => setNaming(false)}
        />
      )}
      <ConfirmDialog
        open={ending !== null}
        title={`End it for ${ending?.name ?? ''}?`}
        confirmLabel="End it"
        onConfirm={async () => {
          if (!ending) return;
          setAll(
            await unwrap(
              engine.DELETE('/api/v1/registry/projects/{project_id}/stand-ins/{stand_in_id}', {
                params: { path: { project_id: projectId, stand_in_id: ending.id } },
              }),
            ),
          );
          setEnding(null);
        }}
        onClose={() => setEnding(null)}
      >
        {ending?.name} cannot approve any more. What they approved until now stays.
      </ConfirmDialog>
    </Card>
  );
}

function NameDialog(props: {
  projectId: string;
  people: Approvers['people'];
  onNamed: (next: Approvers) => void;
  onClose: () => void;
}) {
  const { projectId, people, onNamed, onClose } = props;
  const today = new Date().toISOString();
  const form = useForm({
    initial: { person: '', until: '', reason: '' },
    validate: ({ person, until, reason }) => ({
      person: person ? null : 'Choose somebody.',
      until: until ? null : 'Choose the last day.',
      reason: reason.trim() ? null : 'Write a reason.',
    }),
    onSubmit: async ({ person, until, reason }) =>
      onNamed(
        await unwrap(
          engine.POST('/api/v1/registry/projects/{project_id}/stand-ins', {
            params: { path: { project_id: projectId } },
            body: { person_id: person, until: endOfDay(until), reason: reason.trim() },
          }),
        ),
      ),
  });
  return (
    <Dialog open title="Name somebody who stands in" onClose={onClose}>
      <Form form={form} submitLabel="Let them approve" onCancel={onClose}>
        <p>
          They may then answer the questions on this page until the last day. They cannot approve
          their own work, and they get no other right.
        </p>
        <SelectField
          label="Person"
          placeholder="Choose somebody"
          options={people.map((it) => ({ value: it.id, label: it.name }))}
          {...form.field('person')}
        />
        <TextField
          label="Last day"
          hint={`At most ${LONGEST_DAYS} days from today.`}
          type="date"
          min={localDate(today)}
          max={localDate(today, LONGEST_DAYS - 1)}
          {...form.field('until')}
        />
        <TextAreaField
          label="Reason"
          hint="For whom, and why. It is kept in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}
