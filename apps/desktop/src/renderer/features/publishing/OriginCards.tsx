/** On a team server: what the desktop app sent along with a version. Nothing of it is official here. */
import {
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { loadOrigin, type Origin } from './requests';

type Score = Origin['scores'][number];
type Decision = Origin['decisions'][number];

export function OriginCards({ versionId }: { versionId: string }) {
  const origin = useRequest((signal) => loadOrigin(versionId, signal), [versionId]);
  return (
    <Load
      state={origin}
      loadingLabel="Looking for its origin"
      isEmpty={(found) => found === null}
      whenEmpty={
        <EmptyState title="This version was not published from a desktop app">
          It was made or imported on this server.
        </EmptyState>
      }
    >
      {(found) => found && <Found origin={found} />}
    </Load>
  );
}

const share = (of: { passed: number; cases: number }): string =>
  of.cases > 0 ? `${formatShare(of.passed / of.cases)} (${of.passed} of ${of.cases})` : 'No cases';

const SCORES: Column<Score>[] = [
  {
    id: 'set',
    header: 'Test set',
    minWidth: 12,
    grow: 2,
    cell: (one) => (
      <span dir="auto">
        {one.test_set_name}, version {one.test_set_version}
      </span>
    ),
  },
  { id: 'passed', header: 'Passed', minWidth: 10, cell: share },
  {
    id: 'critical',
    header: 'Critical failures',
    minWidth: 7,
    align: 'end',
    cell: (one) => one.critical_failures.toLocaleString(),
  },
  {
    id: 'slices',
    header: 'By category',
    minWidth: 14,
    grow: 2,
    cell: (one) => one.slices.map((part) => `${part.name}: ${share(part)}`).join('; ') || 'None',
  },
  {
    id: 'when',
    header: 'Finished',
    minWidth: 10,
    cell: (one) => formatDateTime(one.finished_at),
  },
];

const DECISIONS: Column<Decision>[] = [
  { id: 'what', header: 'About', minWidth: 12, cell: (one) => <span dir="auto">{one.what}</span> },
  {
    id: 'said',
    header: 'Decision',
    minWidth: 8,
    cell: (one) => (
      <StatusLabel tone="quiet">{one.is_approved ? 'Approved' : 'Refused'}</StatusLabel>
    ),
  },
  {
    id: 'reason',
    header: 'Reason',
    minWidth: 14,
    grow: 2,
    cell: (one) => <span dir="auto">{one.reason}</span>,
  },
  { id: 'who', header: 'By', minWidth: 8, cell: (one) => <span dir="auto">{one.decided_by}</span> },
  {
    id: 'when',
    header: 'When',
    minWidth: 10,
    cell: (one) => formatDateTime(one.decided_at),
  },
];

function Found({ origin }: { origin: Origin }) {
  return (
    <div className="nx-stack">
      <Card title="Published from a desktop app">
        <KeyValueList
          items={[
            { label: 'Published by', value: <span dir="auto">{origin.published_by}</span> },
            { label: 'When', value: formatDateTime(origin.published_at) },
            { label: 'Computer', value: <span dir="auto">{origin.computer}</span> },
            {
              label: 'Called there',
              value: (
                <span dir="auto">
                  {origin.line_name_there}, v{origin.number_there}
                </span>
              ),
            },
          ]}
        />
        {!origin.has_rows && (
          <Notice tone="info" title="The trail ends on that computer">
            The training rows were not sent. Nobody can follow this version to its sources from
            here.
          </Notice>
        )}
        {origin.notes.length > 0 && (
          <ul>
            {origin.notes.map((note) => (
              <li key={note} dir="auto">
                {note}
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card title="Test results from that computer, not official">
        {origin.scores.length > 0 ? (
          <DataTable
            label="Test results from that computer, not official"
            layout="fit"
            columns={SCORES}
            rows={origin.scores}
            rowId={(one) => one.run_id}
          />
        ) : (
          <p>The version was not tested there.</p>
        )}
      </Card>
      <Card title="Decisions from that computer, not official">
        {origin.decisions.length > 0 ? (
          <DataTable
            label="Decisions from that computer, not official"
            layout="fit"
            columns={DECISIONS}
            rows={origin.decisions}
            rowId={(one) => `${one.decided_at} ${one.what} ${one.decided_by}`}
          />
        ) : (
          <p>Nobody had decided about the version there.</p>
        )}
      </Card>
    </div>
  );
}
