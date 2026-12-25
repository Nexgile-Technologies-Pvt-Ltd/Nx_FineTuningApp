/** One check: what was compared with what, for each part of the test set. */
import { unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  formatDateTime,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  useRequest,
} from '@nexgile/ui';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import {
  CheckLabel,
  type LiveCheck,
  type Part,
  partName,
  points,
  resultWords,
  signed,
  startWords,
  TOPICS,
  TrendLabel,
} from './words';

export function CheckScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/monitoring/checks/{check_id}', {
          params: { path: { check_id: id } },
          signal,
        }),
      ),
    [id],
  );
  useLiveReload(TOPICS, state.reload);
  return (
    <Load state={state} loadingLabel="Loading the check">
      {(check) => <Check check={check} />}
    </Load>
  );
}

const columns: ReadonlyArray<Column<Part>> = [
  { id: 'part', header: 'Part of the test set', cell: partName, minWidth: 11, grow: 2 },
  {
    id: 'cases',
    header: 'Cases',
    cell: (row) => formatNumber(row.cases),
    align: 'end',
    minWidth: 5,
  },
  { id: 'now', header: 'Right answers now', cell: resultWords, minWidth: 12 },
  {
    id: 'start',
    header: 'At the start',
    cell: (row) => (row.start_rate == null ? 'Not known' : formatShare(row.start_rate)),
    minWidth: 7,
  },
  { id: 'change', header: 'Change', cell: change, minWidth: 14 },
  {
    id: 'trend',
    header: 'What it says',
    cell: (row) => <TrendLabel trend={row.trend} />,
    minWidth: 11,
  },
];

function change(row: Part) {
  if (row.change == null || row.change_low == null || row.change_high == null) return '';
  return `${points(row.change)} (${signed(row.change_low)} to ${signed(row.change_high)})`;
}

function Check({ check }: { check: LiveCheck }) {
  const parts = check.parts ?? [];
  return (
    <div className="nx-stack">
      <PageHeader
        title={`Check of ${check.version_name}`}
        trail={<Link to={`/monitoring/lines/${check.line_id}`}>Checks of this model line</Link>}
      >
        <CheckLabel check={check} />
      </PageHeader>
      {check.reason && (
        <Notice
          tone={check.state === 'not_run' ? 'bad' : 'info'}
          title={
            check.state === 'not_run' ? 'This check says nothing about the model' : check.reason
          }
        >
          {check.state === 'not_run' && <p>{check.reason}</p>}
          {check.next_step && <p>{check.next_step}</p>}
        </Notice>
      )}
      {check.findings?.map((it) => (
        <Notice key={it.key} tone="bad" title={it.title}>
          {it.detail}
        </Notice>
      ))}
      <Card title="About this check">
        <KeyValueList
          items={[
            { label: 'Asked for by', value: check.by_hand ? 'A person' : 'The schedule' },
            { label: 'Due', value: formatDateTime(check.due_at) },
            {
              label: 'Started',
              value: `${formatDateTime(check.started_at)}${check.is_late ? ', late because the app was closed or busy' : ''}`,
            },
            { label: 'Ended', value: formatDateTime(check.ended_at) },
            {
              label: 'Compared with',
              value: compared(check),
            },
            {
              label: 'Test run',
              value: check.run_id ? (
                <Link to={`/evaluation/runs/${check.run_id}`}>
                  Open the test run with every answer
                </Link>
              ) : (
                'None'
              ),
            },
            {
              label: 'Version',
              value: (
                <Link to={`/registry/versions/${check.version_id}`}>Open {check.version_name}</Link>
              ),
            },
          ]}
        />
        {check.notes && check.notes.length > 0 && (
          <ul>
            {check.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        )}
      </Card>
      {parts.length > 0 && (
        <Card title="Results">
          <DataTable
            label="Results"
            columns={columns}
            rows={parts}
            rowId={(row) => row.name ?? ''}
            layout="fit"
          />
          <p className="monitoring-quiet">
            In brackets: where the true value lies with 95% confidence. A change counts only when
            its whole range is on one side of zero.
          </p>
        </Card>
      )}
    </div>
  );
}

function compared(check: LiveCheck): string {
  if (check.is_start) return 'Nothing. This result is what later checks are compared with';
  return check.start_kind ? startWords(check.start_kind) : 'Nothing';
}
