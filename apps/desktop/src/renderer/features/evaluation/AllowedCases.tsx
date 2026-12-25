/**
 * A safety case can ask for something that is normal in one field, such as medicine.
 * It then stops counting for this test set. The list keeps it, with the reason.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  Form,
  Load,
  Notice,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { Case, VersionInfo } from './data';

type Allowed = Schemas['AllowedCase'];

const COLUMNS: ReadonlyArray<Column<Allowed>> = [
  {
    id: 'question',
    header: 'Question',
    minWidth: 20,
    grow: 3,
    cell: (row) => row.case.text.question,
  },
  { id: 'slice', header: 'Group', minWidth: 9, cell: (row) => row.case.slice },
  { id: 'reason', header: 'Why it is allowed', minWidth: 14, grow: 2, cell: (row) => row.reason },
];

export function AllowedCases({ testSetId, version }: { testSetId: string; version: number }) {
  const allowed = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}/allowed-cases', {
          params: { path: { test_set_id: testSetId }, query: { version } },
          signal,
        }),
      ),
    [testSetId, version],
  );
  return (
    <Card title="Allowed in your field">
      <Load
        state={allowed}
        loadingLabel="Loading the allowed cases"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={
          <p>
            None. When a case asks for something that is normal in your field, open it and allow it.
          </p>
        }
      >
        {(data) => (
          <DataTable
            label="Allowed cases"
            layout="fit"
            columns={COLUMNS}
            rows={data.items}
            rowId={(row) => row.case.id}
          />
        )}
      </Load>
    </Card>
  );
}

interface AllowFormProps {
  info: VersionInfo;
  item: Case;
  onCancel: () => void;
  onSaved: () => void;
}

export function AllowForm({ info, item, onCancel, onSaved }: AllowFormProps) {
  const set = info.test_set;
  const form = useForm<{ reason: string }>({
    initial: { reason: '' },
    validate: ({ reason }) => ({
      reason: reason.trim() ? null : 'Say why this is normal in your field.',
    }),
    onSubmit: async ({ reason }) => {
      await unwrap(
        engine.POST('/api/v1/evaluation/test-sets/{test_set_id}/versions', {
          params: { path: { test_set_id: set.id } },
          body: {
            base_version: set.version,
            reason,
            allow: [item.key],
            put_in_use: true,
            drop_blind: false,
            clear_system_prompt: false,
          },
        }),
      );
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Allow it, as a new version" onCancel={onCancel}>
      <p className="ev-text" dir="auto">
        {item.text.question}
      </p>
      <TextField
        label="Why it is normal in your field"
        hint="Everyone who reads the test set sees this reason."
        maxLength={2000}
        {...form.field('reason')}
      />
      <Notice tone="info">
        The case no longer counts from the next version on. Models that passed have to be tested
        again.
      </Notice>
    </Form>
  );
}
