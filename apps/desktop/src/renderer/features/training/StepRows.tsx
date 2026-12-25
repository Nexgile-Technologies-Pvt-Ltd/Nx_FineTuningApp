/** The values around one step, for the panel behind a mark of a chart. */
import { type Column, DataTable, formatNumber } from '@nexgile/ui';
import type { StageValues, StepEvent } from './data';
import { gpuUse } from './words';

const AROUND = 10;

const number = (value: number | null | undefined, digits = 4) =>
  value == null ? 'no data' : formatNumber(value, { maximumSignificantDigits: digits });

const columns: ReadonlyArray<Column<StepEvent>> = [
  { id: 'step', header: 'Step', cell: (it) => formatNumber(it.step), align: 'end', minWidth: 4 },
  { id: 'loss', header: 'Loss', cell: (it) => number(it.loss), align: 'end', minWidth: 5 },
  { id: 'rate', header: 'Learning rate', cell: (it) => it.learning_rate.toExponential(2) },
  { id: 'grad', header: 'Gradient norm', cell: (it) => number(it.grad_norm), align: 'end' },
  {
    id: 'speed',
    header: 'Tokens per second',
    cell: (it) => number(it.tokens_per_second),
    align: 'end',
  },
  { id: 'gpu', header: 'GPU use', cell: (it) => gpuUse(it.gpus), minWidth: 9 },
];

export function StepRows({ values, step }: { values: StageValues; step: number }) {
  const rows = values.steps.filter((it) => Math.abs(it.step - step) <= AROUND);
  return (
    <DataTable
      label={`Steps around ${step}`}
      columns={columns}
      rows={rows}
      rowId={(it) => String(it.step)}
      layout="fit"
    />
  );
}
