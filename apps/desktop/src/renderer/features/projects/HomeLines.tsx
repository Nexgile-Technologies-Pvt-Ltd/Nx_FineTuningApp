/** Each model line in one row: where it is, what needs attention, and what it cost. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  NO_VALUE,
  useCursorRows,
} from '@nexgile/ui';
import { useMemo } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { type HomeValue, micros, money, paidWords } from './home-words';
import { STATES, StateLabel } from './stages';
import { linePath } from './words';

type HomeLine = Schemas['HomeLine'];
type Money = Schemas['Money'];

interface LineFigures {
  requests: number;
  paid: string;
  saving: Money | null;
}

/** What each line did in the period: its models and its GPUs together. */
export function byLine(value: HomeValue): Map<string, LineFigures> {
  const parts = new Map<string, HomeValue['rows']>();
  for (const row of value.rows) {
    if (row.line_id) parts.set(row.line_id, [...(parts.get(row.line_id) ?? []), row]);
  }
  return new Map(
    [...parts].map(([line, rows]) => {
      const paid = new Map<string, number>();
      let saved: number | null = null;
      let currency = '';
      for (const { sums } of rows) {
        for (const amount of sums.paid) {
          paid.set(amount.currency, (paid.get(amount.currency) ?? 0) + micros(amount));
        }
        if (!sums.saving) continue;
        saved = (saved ?? 0) + micros(sums.saving);
        currency = sums.saving.currency;
      }
      const all = {
        requests: rows.reduce((sum, { sums }) => sum + sums.requests, 0),
        requests_without_price: rows.reduce(
          (sum, { sums }) => sum + sums.requests_without_price,
          0,
        ),
        gpu_seconds: String(rows.reduce((sum, { sums }) => sum + Number(sums.gpu_seconds), 0)),
        paid: [...paid].map(([code, sum]) => ({ currency: code, amount_micros: String(sum) })),
      };
      return [
        line,
        {
          requests: all.requests,
          paid: paidWords(all),
          saving: saved === null ? null : { currency, amount_micros: String(saved) },
        },
      ];
    }),
  );
}

/** The heading of the column says already that the stage needs attention. */
const inWords = ({ title, state }: HomeLine['now']) =>
  state === 'needs_attention' ? title : `${title} ${STATES[state].words.toLowerCase()}`;

export function HomeLines(props: { projectId: string | null; value: HomeValue | null }) {
  const { projectId, value } = props;
  const navigate = useNavigate();
  const figures = useMemo(() => (value ? byLine(value) : null), [value]);
  const rows = useCursorRows<HomeLine>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/projects/home/lines', {
          params: {
            query: {
              // Each stage of each line is asked from its own module.
              limit: Math.min(limit, 25),
              ...(projectId ? { project_id: projectId } : {}),
              ...(cursor ? { cursor } : {}),
            },
          },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [projectId],
  );
  const columns = useMemo<ReadonlyArray<Column<HomeLine>>>(
    () => [
      {
        id: 'name',
        header: 'Model line',
        cell: (line) => <bdi>{line.name}</bdi>,
        minWidth: 8,
        grow: 3,
      },
      ...(projectId
        ? []
        : [
            {
              id: 'project',
              header: 'Project',
              cell: (line: HomeLine) => <bdi>{line.project}</bdi>,
              minWidth: 7,
              grow: 2,
            },
          ]),
      {
        id: 'now',
        header: 'Where it is',
        cell: ({ now }) => (
          <span className="projects-state">
            {now.title} <StateLabel look={STATES[now.state]} />
          </span>
        ),
        // Wide enough for “Build dataset” and “Needs attention”.
        minWidth: 15.5,
        grow: 2,
      },
      {
        id: 'attention',
        header: 'Needs attention',
        cell: ({ attention: [first, ...more] }) => {
          if (!first) return 'Nothing';
          return more.length > 0 ? `${inWords(first)}, ${more.length} more` : inWords(first);
        },
        minWidth: 13.5,
        grow: 3,
      },
      {
        id: 'requests',
        header: 'Requests',
        cell: (line) => formatNumber(figures?.get(line.line_id)?.requests ?? null),
        align: 'end',
        minWidth: 5.5,
      },
      {
        id: 'cost',
        header: 'Cost',
        cell: (line) => figures?.get(line.line_id)?.paid ?? NO_VALUE,
        align: 'end',
        minWidth: 6.5,
      },
      {
        id: 'saving',
        header: 'Saving',
        cell: (line) => money(figures?.get(line.line_id)?.saving),
        align: 'end',
        minWidth: 6.5,
      },
    ],
    [projectId, figures],
  );
  return (
    <DataTable
      label="Model lines"
      columns={columns}
      rows={rows}
      rowId={(line) => line.line_id}
      onOpenRow={(line) =>
        void navigate(linePath({ id: line.line_id, project_id: line.project_id }))
      }
      whenEmpty={
        <EmptyState
          title="No model line yet"
          action={<Button onClick={() => void navigate('/projects')}>Go to the model lines</Button>}
        >
          A model line is one task that a model should do, such as sorting claims.
        </EmptyState>
      }
    />
  );
}
