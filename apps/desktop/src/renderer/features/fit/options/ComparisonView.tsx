/** One test of the cheaper options: what it found, and one line for each option. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  ConfirmDialog,
  Button,
  DataTable,
  formatBytes,
  formatDateTime,
  formatNumber,
  formatShare,
  JobStatusLabel,
  Notice,
  plural,
  Progress,
  StatusLabel,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { money } from '../estimate/ResultView';

export type Comparison = Schemas['FitComparison'];
type Result = Schemas['FitOptionResult'];
type Option = Schemas['FitOption'];

export const KINDS: Record<Option['kind'], string> = {
  current_prompt: 'Current prompt',
  improved_prompt: 'Improved prompt',
  small_model: 'Smaller stock model',
  retrieval: 'With retrieval',
};

function Answer({ it }: { it: Result }) {
  if (it.option.switched_off) return <StatusLabel tone="quiet">Switched off</StatusLabel>;
  if (it.state === null) return <StatusLabel tone="quiet">Not tested</StatusLabel>;
  if (it.state !== 'succeeded') return <JobStatusLabel state={it.state} />;
  if (it.passes === null) return <StatusLabel tone="warn">Not decided</StatusLabel>;
  if (!it.passes) return <StatusLabel tone="bad">Does not pass</StatusLabel>;
  return <StatusLabel tone="good">{it.suggested ? 'Passes, suggested' : 'Passes'}</StatusLabel>;
}

function why(it: Result): string {
  const said = it.option.not_tested ?? it.problem ?? it.assessment ?? '';
  if (!it.score?.errors) return said;
  const missing = plural(it.score.errors, 'case has', 'cases have');
  return `${missing} no answer, and count as wrong. ${said}`;
}

const seconds = (ms: number | null): string =>
  ms === null ? 'no data' : `${formatNumber(ms / 1000, { maximumFractionDigits: 1 })} s`;

const COLUMNS: ReadonlyArray<Column<Result>> = [
  {
    id: 'option',
    header: 'Option',
    grow: 2,
    cell: (it) =>
      it.option.kind === 'small_model' && it.option.model_id
        ? `${it.option.label}, smaller model`
        : it.option.label,
  },
  { id: 'answer', header: 'Answer', cell: (it) => <Answer it={it} /> },
  {
    id: 'score',
    header: 'Cases passed',
    align: 'end',
    cell: (it) =>
      it.score
        ? `${formatNumber(it.score.passed)} of ${formatNumber(it.score.cases)}`
        : it.state && it.cases_total > 0
          ? `${formatNumber(it.cases_done)} of ${formatNumber(it.cases_total)} done`
          : '',
  },
  {
    id: 'interval',
    header: 'True rate, 95% sure',
    align: 'end',
    cell: (it) =>
      it.score && it.score.low !== null && it.score.high !== null
        ? `${formatShare(it.score.low)} to ${formatShare(it.score.high)}`
        : '',
  },
  {
    id: 'cost',
    header: 'Cost of 1,000 cases',
    align: 'end',
    cell: (it) => (it.score ? (it.cost_per_1000 ? money(it.cost_per_1000) : 'not known') : ''),
  },
  {
    id: 'time',
    header: '95% are faster than',
    align: 'end',
    cell: (it) => (it.score ? seconds(it.latency_p95_ms) : ''),
  },
  { id: 'why', header: 'Why', grow: 3, cell: why },
];

export function ComparisonView(props: { comparison: Comparison; onChanged?: () => void }) {
  const { comparison, onChanged } = props;
  const [stopping, setStopping] = useState(false);
  const tested = comparison.results.filter((it) => it.state !== null);
  const total = tested.reduce((sum, it) => sum + it.cases_total, 0);
  const done = tested.reduce((sum, it) => sum + it.cases_done, 0);
  const downloads = comparison.results.flatMap((it) => it.option.downloads);
  return (
    <Card
      title={comparison.running ? 'The test is running' : comparison.headline}
      actions={
        comparison.running &&
        onChanged && <Button onClick={() => setStopping(true)}>Stop the test</Button>
      }
    >
      {comparison.running ? (
        <Progress
          label="Cases answered by all options"
          value={total > 0 ? done / total : null}
          detail={`${formatNumber(done)} of ${formatNumber(total)}`}
        />
      ) : (
        <p>{comparison.detail}</p>
      )}
      <p>
        All options were tested on version {comparison.test_set_version} of “
        {comparison.test_set_name}”, started {formatDateTime(comparison.created_at)}. The hidden
        cases were not used.
      </p>
      {comparison.newer_test_set !== null && (
        <Notice tone="warn" title="The test set has changed since then">
          Version {comparison.newer_test_set} is in use now. Test the options again before you
          decide anything.
        </Notice>
      )}
      <DataTable
        label="Result of each option"
        layout="fit"
        columns={COLUMNS}
        rows={comparison.results}
        rowId={(it) => it.option.key}
      />
      <Downloads downloads={downloads} />
      <ConfirmDialog
        open={stopping}
        title="Stop the test?"
        confirmLabel="Stop the test"
        cancelLabel="Keep testing"
        onClose={() => setStopping(false)}
        onConfirm={async () => {
          await unwrap(
            engine.POST('/api/v1/fit/options/{comparison_id}/cancel', {
              params: { path: { comparison_id: comparison.id } },
            }),
          );
          setStopping(false);
          onChanged?.();
        }}
      >
        Options that are finished keep their results. The others stay without one.
      </ConfirmDialog>
    </Card>
  );
}

export function Downloads({ downloads }: { downloads: Schemas['FitDownload'][] }) {
  if (downloads.length === 0) return null;
  return (
    <Notice tone="info" title="Small models that you can download">
      <ul>
        {downloads.map((it) => (
          <li key={it.id}>
            {it.name}, {it.bytes === null ? 'size not known' : formatBytes(Number(it.bytes))}
          </li>
        ))}
      </ul>
    </Notice>
  );
}
