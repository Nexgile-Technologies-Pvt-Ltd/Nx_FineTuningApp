/** The blind part: how often it was used, and the one way to open it. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  Load,
  Notice,
  Progress,
  StatusLabel,
  TextAreaField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import type { Schemas } from '@nexgile/api-client';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { VersionInfo } from './data';

type BlindUse = Schemas['BlindUse'];

const KIND = {
  run: { tone: 'info', words: 'Used in a run' },
  opened: { tone: 'warn', words: 'Opened' },
  case_opened: { tone: 'warn', words: 'One case opened' },
  searched: { tone: 'warn', words: 'Searched for a text' },
  refused: { tone: 'bad', words: 'Refused' },
} as const;

const COLUMNS: ReadonlyArray<Column<BlindUse>> = [
  { id: 'at', header: 'When', minWidth: 11, cell: (row) => formatDateTime(row.at) },
  {
    id: 'kind',
    header: 'What',
    minWidth: 12,
    cell: (row) => <StatusLabel tone={KIND[row.kind].tone}>{KIND[row.kind].words}</StatusLabel>,
  },
  {
    id: 'version',
    header: 'Version',
    minWidth: 6,
    grow: 0,
    align: 'end',
    cell: (row) => row.version,
  },
  {
    id: 'reason',
    header: 'Reason',
    minWidth: 16,
    grow: 3,
    cell: (row) => row.reason || 'None given',
  },
  {
    id: 'counted',
    header: 'Counts',
    minWidth: 12,
    cell: (row) =>
      row.kind !== 'run' ? 'Not a run' : row.counted === false ? 'No, it gave no result' : 'Yes',
  },
];

export function BlindTab({ info, onChanged }: { info: VersionInfo; onChanged: () => void }) {
  const set = info.test_set;
  const [opening, setOpening] = useState(false);
  const uses = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}/blind-uses', {
          params: { path: { test_set_id: set.id } },
          signal,
        }),
      ),
    [set.id, info],
  );
  if (set.blind_state === 'none') {
    return (
      <EmptyState title="This version has no blind cases">
        Without them you cannot see whether a model is also good at questions that nobody tuned it
        for, and the gate does not pass. Add cases that are marked as blind.
      </EmptyState>
    );
  }
  const used = set.blind_runs_used;
  const limit = set.blind_run_limit;
  return (
    <div className="nx-stack">
      {set.blind_state === 'opened' ? (
        <Notice tone="warn" title="Somebody opened this blind part.">
          It no longer counts as blind for any gate. Add new blind cases, and take the old ones out.
        </Notice>
      ) : (
        <>
          <Progress
            label="Runs against the blind part"
            value={limit === 0 ? 1 : used / limit}
            detail={`${used} of ${limit} used`}
          />
          {used >= limit && (
            <Notice tone="bad" title="The limit is reached.">
              After {limit} runs, a good result may only show that the model was tuned to these
              cases. Replace them with new blind cases. Then the count starts again.
            </Notice>
          )}
        </>
      )}
      <Load
        state={uses}
        loadingLabel="Loading the uses"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={
          <EmptyState title="Not used yet">Every run and every look is listed here.</EmptyState>
        }
      >
        {(data) => (
          <DataTable
            label="Uses of the blind part"
            layout="fit"
            columns={COLUMNS}
            rows={data.items}
            rowId={(row) => row.id}
          />
        )}
      </Load>
      {set.blind_state === 'blind' && (
        <div>
          <Button variant="danger" onClick={() => setOpening(true)}>
            Open the blind part
          </Button>
        </div>
      )}
      <Dialog open={opening} title="Open the blind part?" onClose={() => setOpening(false)}>
        <OpenForm
          info={info}
          onCancel={() => setOpening(false)}
          onOpened={() => {
            setOpening(false);
            onChanged();
          }}
        />
      </Dialog>
    </div>
  );
}

function OpenForm(props: { info: VersionInfo; onCancel: () => void; onOpened: () => void }) {
  const set = props.info.test_set;
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({ reason: reason.trim() ? null : 'Enter a reason.' }),
    onSubmit: async ({ reason }) => {
      await unwrap(
        engine.POST('/api/v1/evaluation/test-sets/{test_set_id}/open-blind', {
          params: { path: { test_set_id: set.id } },
          body: { version: set.version, reason },
        }),
      );
      props.onOpened();
    },
  });
  return (
    <Form form={form} submitLabel="Open it for good" onCancel={props.onCancel}>
      <Notice tone="warn" title="This cannot be taken back.">
        Everybody can then read the {set.blind_cases} hidden cases, and they no longer count as
        blind. No model can pass the gate with them any more. Those that passed, also the live
        version, need new blind cases and another run.
      </Notice>
      <TextAreaField
        label="Reason"
        hint="It goes into the activity log."
        {...form.field('reason')}
      />
    </Form>
  );
}
