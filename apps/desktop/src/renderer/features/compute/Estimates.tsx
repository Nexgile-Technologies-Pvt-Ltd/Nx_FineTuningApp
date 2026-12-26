/** Estimates of earlier runs beside what was measured in them (TRN-4). */
import { unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  formatDateTime,
  formatDuration,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  plural,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { type Comparison, errorInWords, formatMemory, howItLearned, timeRange } from './words';

const COLUMNS: Column<Comparison>[] = [
  {
    id: 'run',
    header: 'Run',
    minWidth: 14,
    grow: 2,
    cell: (run) => (
      <>
        {run.model_id || 'Unknown model'}, {howItLearned(run.method)}, {run.weight_bits} bits
        <br />
        <small>
          {run.device}, {formatDateTime(run.created_at)}
        </small>
      </>
    ),
  },
  {
    id: 'estimated',
    header: 'Memory, estimated',
    align: 'end',
    cell: (run) => formatMemory(run.estimated_bytes),
  },
  {
    id: 'measured',
    header: 'Memory, measured',
    align: 'end',
    cell: (run) =>
      run.measured_bytes === null ? 'not measured' : formatMemory(run.measured_bytes),
  },
  { id: 'error', header: 'Error', minWidth: 9, cell: (run) => errorInWords(run.error) },
  {
    id: 'time',
    header: 'Training time',
    minWidth: 14,
    cell: (run) => (
      <>
        Estimated: {timeRange(run.low_seconds, run.high_seconds)}
        <br />
        Measured: {run.measured_seconds === null ? 'no' : formatDuration(run.measured_seconds)}
      </>
    ),
  },
];

export function Estimates() {
  const runs = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/compute/estimates', { signal })),
    [],
  );
  const [open, setOpen] = useState<Comparison | null>(null);
  return (
    <Load
      state={runs}
      loadingLabel="Loading the estimates"
      isEmpty={({ items }) => items.length === 0}
      whenEmpty={
        <EmptyState title="No run was estimated yet">
          Start a training run. Its estimate appears here, and its measurement when it has ended.
        </EmptyState>
      }
    >
      {({ items }) => (
        <Card title="Estimates and measurements">
          <Accuracy runs={items} />
          <DataTable
            label="Runs with their estimate and their measurement"
            layout="fit"
            columns={COLUMNS}
            rows={items}
            rowId={(run) => run.run_id}
            onOpenRow={setOpen}
          />
          <Dialog
            open={open !== null}
            title="Parts of the memory"
            size="large"
            onClose={() => setOpen(null)}
          >
            {open && <Parts run={open} />}
          </Dialog>
        </Card>
      )}
    </Load>
  );
}

function Accuracy({ runs }: { runs: readonly Comparison[] }) {
  const errors = runs.flatMap((run) => (run.error === null ? [] : [run.error]));
  if (errors.length === 0) {
    return (
      <Notice tone="info" title="Nothing was measured yet">
        The first run on a GPU shows how good the estimates are for it.
      </Notice>
    );
  }
  const worst = errors.reduce((a, b) => (Math.abs(b) > Math.abs(a) ? b : a));
  const low = errors.filter((error) => error < 0).length;
  return (
    <p>
      {plural(errors.length, 'run was', 'runs were')} measured. The largest error is:{' '}
      {errorInWords(worst)}. {low > 0 && `The estimate was too low for ${formatNumber(low)}.`}
    </p>
  );
}

function Parts({ run }: { run: Comparison }) {
  const isMeasured = run.parts.some((part) => part.measured_bytes !== null);
  return (
    <>
      <DataTable
        label="Parts of the memory"
        layout="fit"
        columns={[
          { id: 'part', header: 'Part', cell: (part) => part.label },
          {
            id: 'estimated',
            header: 'Estimated',
            align: 'end',
            minWidth: 6,
            cell: (part) => formatMemory(part.estimated_bytes),
          },
          {
            id: 'measured',
            header: 'Measured',
            align: 'end',
            minWidth: 6,
            cell: (part) =>
              part.measured_bytes === null ? 'no value' : formatMemory(part.measured_bytes),
          },
          {
            id: 'formula',
            header: 'How it was calculated',
            minWidth: 16,
            grow: 3,
            cell: (part) => part.formula,
          },
        ]}
        rows={run.parts}
        rowId={(part) => part.name}
      />
      <KeyValueList
        items={[
          { label: 'Together, estimated', value: formatMemory(run.estimated_bytes) },
          {
            label: 'Together, measured',
            value: run.measured_bytes === null ? 'not measured' : formatMemory(run.measured_bytes),
          },
          { label: 'Error', value: errorInWords(run.error) },
          {
            label: 'Speed',
            value:
              run.tokens_per_second === null
                ? 'not measured'
                : `${formatNumber(run.tokens_per_second, { maximumFractionDigits: 0 })} tokens per second`,
          },
        ]}
      />
      {!isMeasured && run.measured_bytes !== null && (
        <p>On a processor, only the memory of the whole training software can be measured.</p>
      )}
    </>
  );
}
