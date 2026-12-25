/** May this version be released? The decision, and every rule behind it (EVL-7, EVL-8). */
import { unwrap } from '@nexgile/api-client';
import type { Schemas } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  Refusal,
  useRequest,
} from '@nexgile/ui';
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { LeakTests } from './LeakTests';
import { PipelineCard } from './PipelineCard';
import { GateLabel, type GateReport, notMet } from './release-words';
import { RuleTable } from './RuleTable';

type Earlier = Schemas['EarlierGate'];

export function ReleaseCheckScreen({ params }: ScreenProps) {
  const id = params['id'] ?? '';
  const report = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/versions/{version_id}/gate', {
          params: { path: { version_id: id } },
          signal,
        }),
      ),
    [id],
  );
  return (
    <Load state={report} loadingLabel="Applying the rules">
      {(data) => <ReleaseCheck report={data} />}
    </Load>
  );
}

function ReleaseCheck({ report }: { report: GateReport }) {
  const { gate, version_name: name } = report;
  const line = gate.line_id;
  const rulesOf = line ? `/evaluation/lines/${line}/rules` : null;
  return (
    <div className="nx-stack">
      <PageHeader
        title={name ? `Release check of ${name}` : 'Release check'}
        trail={line && <Link to={`/evaluation?line=${line}`}>Test sets</Link>}
      >
        Only a version that passes every rule can answer real users.
      </PageHeader>
      <Decision report={report} />
      {gate.rules && gate.rules.length > 0 && (
        <RuleTable rules={gate.rules} currency={report.currency} />
      )}
      <Card title="What this decision rests on">
        <KeyValueList
          items={[
            { label: 'Decided', value: formatDateTime(gate.decided_at) },
            {
              label: 'Test run',
              value: <To run={gate.run_id}>Open the run</To>,
            },
            {
              label: 'Test set',
              value: gate.test_set_id ? (
                <Link
                  to={`/evaluation/test-sets/${gate.test_set_id}?version=${gate.test_set_version}`}
                >
                  {report.test_set_name ?? 'Test set'}, version {gate.test_set_version}
                </Link>
              ) : (
                'None'
              ),
            },
            {
              label: 'Safety run',
              value: <To run={gate.safety_run_id}>Open the safety run</To>,
            },
            {
              label: 'Run about general skills',
              value: <To run={gate.general_run_id}>Open the run about general skills</To>,
            },
            {
              label: 'Rules',
              value:
                rulesOf && gate.policy_version != null ? (
                  <Link to={rulesOf}>Version {gate.policy_version}</Link>
                ) : (
                  'None'
                ),
            },
            {
              label: 'Reason for these rules',
              value: gate.policy_change_reason ?? 'Nobody changed them',
            },
          ]}
        />
      </Card>
      <LeakTests versionId={gate.version_id} lineId={line ?? null} />
      <PipelineCard versionId={gate.version_id} />
      {gate.earlier && gate.earlier.length > 0 && <EarlierResults rows={gate.earlier} />}
    </div>
  );
}

const To = ({ run, children }: { run: string | null | undefined; children: ReactNode }) =>
  run ? <Link to={`/evaluation/runs/${run}`}>{children}</Link> : <>None</>;

function Decision({ report: { gate } }: { report: GateReport }) {
  if (gate.status === 'passed') {
    return (
      <Notice
        tone="good"
        title="This version may be released."
        action={<Link to={`/registry/versions/${gate.version_id}`}>Go to the version</Link>}
      >
        <span dir="auto">{gate.summary}</span>
      </Notice>
    );
  }
  const [first, ...others] = notMet(gate.rules ?? []);
  const because =
    gate.status === 'not_passed' && first
      ? `${first.detail}${others.length > 0 ? ` ${plural(others.length, 'more rule is', 'more rules are')} not met.` : ''}`
      : gate.summary;
  return (
    <Refusal
      title={
        gate.status === 'out_of_date'
          ? 'This version passed before, and has to be tested again.'
          : 'This version cannot be released.'
      }
      rule={
        <span dir="auto">
          {first?.title ?? 'A version needs a finished run with the test set that decides'}
        </span>
      }
      because={<span dir="auto">{because}</span>}
      nextStep={<span dir="auto">{gate.next_step}</span>}
      action={
        gate.test_set_id ? (
          <Link to={`/evaluation/test-sets/${gate.test_set_id}`}>Go to the test set</Link>
        ) : (
          gate.line_id && <Link to={`/evaluation?line=${gate.line_id}`}>Go to the test sets</Link>
        )
      }
    />
  );
}

const EARLIER: ReadonlyArray<Column<Earlier>> = [
  { id: 'when', header: 'When', minWidth: 11, cell: (row) => formatDateTime(row.decided_at) },
  {
    id: 'status',
    header: 'Result',
    minWidth: 9,
    grow: 0,
    cell: (row) => <GateLabel status={row.status} />,
  },
  {
    id: 'rules',
    header: 'Rules',
    minWidth: 12,
    cell: (row) => (
      <>
        Version {row.policy_version}
        {row.policy_change_reason && (
          <div className="nx-hint" dir="auto">
            {row.policy_change_reason}
          </div>
        )}
      </>
    ),
  },
  {
    id: 'summary',
    header: 'Why',
    minWidth: 20,
    grow: 4,
    cell: (row) => <span dir="auto">{row.summary}</span>,
  },
];

function EarlierResults({ rows }: { rows: readonly Earlier[] }) {
  return (
    <>
      <h2>Earlier results</h2>
      <DataTable
        label="Earlier results"
        layout="fit"
        columns={EARLIER}
        rows={rows}
        rowId={(row) => row.gate_id}
      />
    </>
  );
}
