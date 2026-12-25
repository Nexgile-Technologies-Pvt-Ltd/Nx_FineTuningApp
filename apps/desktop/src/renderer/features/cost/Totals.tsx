/** Costs added up by project, line, job, agent, business unit or cost centre. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatCompact,
  formatNumber,
  Load,
  Notice,
  plural,
  SelectField,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { Chosen, CostQuery } from './CostScreen';
import { filterFor, GROUPS, type GroupBy, inAll, rowLabel, sum, type Total } from './text';

export function Totals({ query, onOpen }: { query: CostQuery; onOpen: (row: Chosen) => void }) {
  const [group, setGroup] = useState<GroupBy>('project');
  const totals = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/cost/totals', {
          params: { query: { ...query, group_by: group } },
          signal,
        }),
      ),
    [group, JSON.stringify(query)],
  );
  const groupLabel = GROUPS.find((it) => it.value === group)?.label ?? '';
  const canOpen = filterFor(group, null) !== null;
  return (
    <Load
      state={totals}
      loadingLabel="Adding up the costs"
      isEmpty={(data) => data.total.entries === 0}
      whenEmpty={
        <EmptyState title="No costs in this period">
          Costs appear here by themselves when a job runs or a model answers a request.
        </EmptyState>
      }
    >
      {({ rows, total }) => (
        <div className="nx-stack">
          <Card title={inAll(total, sum(total))}>
            <p>
              {plural(total.entries, 'cost', 'costs')},{' '}
              {formatCompact(Number(total.input_tokens) + Number(total.output_tokens))} tokens,{' '}
              {gpuHours(total)} GPU hours.
              {total.estimated_entries > 0 &&
                ` ${plural(total.estimated_entries, 'cost is', 'costs are')} estimated.`}
            </p>
          </Card>
          {total.open_entries > 0 && (
            <Notice
              tone="warn"
              title={`${plural(total.open_entries, 'cost has', 'costs have')} no price yet and ${total.open_entries === 1 ? 'is' : 'are'} not in the sum.`}
              action={
                <Button
                  onClick={() =>
                    onOpen({ label: 'costs without a price', filter: { open_only: true } })
                  }
                >
                  Show them
                </Button>
              }
            >
              Add the missing price in the price book, and the app fills in the amount.
            </Notice>
          )}
          <Toolbar label="Order">
            <SelectField<GroupBy>
              label="Add up by"
              value={group}
              onChange={setGroup}
              options={GROUPS}
            />
          </Toolbar>
          <DataTable
            label={`Costs by ${groupLabel.toLowerCase()}`}
            columns={columns(group, groupLabel)}
            rows={rows}
            rowId={(row) => row.key ?? ''}
            defaultSort={{ column: 'amount', direction: 'descending' }}
            {...(canOpen && {
              onOpenRow: (row: Total) => {
                const filter = filterFor(group, row.key);
                if (filter) onOpen({ label: `“${rowLabel(group, row)}”`, filter });
              },
            })}
          />
        </div>
      )}
    </Load>
  );
}

const gpuHours = (row: Total): string => formatNumber(Number(row.gpu_seconds) / 3600);

function columns(group: GroupBy, name: string): Array<Column<Total>> {
  return [
    {
      id: 'name',
      header: name,
      cell: (row) => rowLabel(group, row),
      sortValue: (row) => rowLabel(group, row),
      minWidth: 14,
      grow: 3,
    },
    {
      id: 'amount',
      header: 'Cost',
      cell: sum,
      // for the order only. Two currencies are never added up on the screen
      sortValue: (row) => Number(row.amounts[0]?.amount_micros ?? 0),
      align: 'end',
      minWidth: 9,
    },
    {
      id: 'entries',
      header: 'Number',
      cell: (row) => formatNumber(row.entries),
      sortValue: (row) => row.entries,
      align: 'end',
      minWidth: 6,
    },
    {
      id: 'open',
      header: 'Without a price',
      cell: (row) => formatNumber(row.open_entries),
      sortValue: (row) => row.open_entries,
      align: 'end',
      minWidth: 9,
    },
    {
      id: 'tokens',
      header: 'Tokens',
      cell: (row) => formatCompact(Number(row.input_tokens) + Number(row.output_tokens)),
      sortValue: (row) => Number(row.input_tokens) + Number(row.output_tokens),
      align: 'end',
      minWidth: 7,
    },
    {
      id: 'gpu',
      header: 'GPU hours',
      cell: gpuHours,
      sortValue: (row) => Number(row.gpu_seconds),
      align: 'end',
      minWidth: 7,
    },
  ];
}
