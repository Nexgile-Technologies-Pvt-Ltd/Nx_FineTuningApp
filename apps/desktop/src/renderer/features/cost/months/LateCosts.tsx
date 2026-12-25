/** Costs and corrections of earlier months that came after those months were closed. */
import { unwrap } from '@nexgile/api-client';
import { type Column, DataTable, EmptyState, formatDateTime, useCursorRows } from '@nexgile/ui';
import { engine } from '../../../app/engine';
import { ACTIVITIES, type Entry } from '../text';

const columns: Array<Column<Entry>> = [
  { id: 'when', header: 'Occurred', cell: (row) => formatDateTime(row.occurred_at), minWidth: 11 },
  {
    id: 'recorded',
    header: 'Added to the ledger',
    cell: (row) => formatDateTime(row.recorded_at),
    minWidth: 11,
  },
  {
    id: 'what',
    header: 'What',
    cell: (row) => (row.corrects ? `Corrects ${row.source_id}` : ACTIVITIES[row.activity]),
    minWidth: 12,
    grow: 2,
  },
  { id: 'line', header: 'Model line', cell: (row) => row.line?.label ?? 'Not assigned', grow: 2 },
  {
    id: 'amount',
    header: 'Cost',
    cell: (row) => row.exact_amount ?? 'No price yet',
    align: 'end',
    minWidth: 9,
  },
];

export function LateCosts({ month }: { month: string }) {
  const rows = useCursorRows<Entry>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/cost/months/{month}/late-costs', {
          params: { path: { month }, query: { cursor, limit } },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [month],
  );
  return (
    <DataTable
      label="Costs from earlier months"
      columns={columns}
      rows={rows}
      rowId={(row) => row.id}
      whenEmpty={
        <EmptyState title="Nothing came late">
          A cost or correction for a month that is closed already is listed here, with the month
          that it belongs to.
        </EmptyState>
      }
    />
  );
}
