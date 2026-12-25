/** Which AI task costs the most (FIT-3): the ranking, the lines behind it, and the files. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatCompact,
  formatDate,
  formatNumber,
  Load,
  Notice,
  PageHeader,
  plural,
  SelectField,
  SidePanel,
  Tabs,
  TextField,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { linkTo, NoProject } from '../project';
import { ChoosePrice } from './ChoosePrice';
import { Files } from './Files';
import {
  type Group,
  GROUPS,
  headline,
  isCalculated,
  type Item,
  lines,
  money,
  nameOf,
  type Ranking,
  type Row,
  spendOf,
  whole,
} from './text';

type View = 'ranking' | 'files';

export function UsageScreen(props: ScreenProps) {
  const { projectId } = props;
  const toImport = linkTo(props, '/fit/usage/import');
  const [view, setView] = useState<View>('ranking');
  const navigate = useNavigate();
  return (
    <div className="nx-stack">
      <PageHeader
        title="Token use"
        actions={
          projectId && (
            <Button variant="primary" onClick={() => void navigate(toImport)}>
              Import token use
            </Button>
          )
        }
      >
        Which of your AI tasks use the most tokens, and what they cost.
      </PageHeader>
      {projectId ? (
        <Tabs<View>
          label="Views"
          active={view}
          onChange={setView}
          tabs={[
            { id: 'ranking', label: 'Ranking' },
            { id: 'files', label: 'Files' },
          ]}
        >
          {view === 'ranking' ? (
            <RankingView projectId={projectId} toImport={toImport} />
          ) : (
            <Files projectId={projectId} />
          )}
        </Tabs>
      ) : (
        <NoProject what="Token use" />
      )}
    </div>
  );
}

function RankingView({ projectId, toImport }: { projectId: string; toImport: string }) {
  const navigate = useNavigate();
  const [group, setGroup] = useState<Group>('task');
  const [firstDay, setFirstDay] = useState('');
  const [lastDay, setLastDay] = useState('');
  const [currency, setCurrency] = useState<string | null>(null);
  const [opened, setOpened] = useState<Item | null>(null);
  const [round, setRound] = useState(0);
  const period = {
    ...(firstDay && { first_day: firstDay }),
    ...(lastDay && { last_day: lastDay }),
  };
  const query = {
    project_id: projectId,
    group_by: group,
    ...period,
    ...(currency && { currency }),
  };
  const ranking = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/fit/usage/ranking', { params: { query }, signal })),
    [JSON.stringify(query), round],
  );
  const ready = ranking.status === 'ready' ? ranking.data : null;
  const filtered = Boolean(firstDay || lastDay);

  return (
    <div className="nx-stack">
      <Toolbar label="Filters">
        <SelectField<Group> label="Rank by" value={group} onChange={setGroup} options={GROUPS} />
        <TextField label="From" optional type="date" value={firstDay} onChange={setFirstDay} />
        <TextField label="To" optional type="date" value={lastDay} onChange={setLastDay} />
        {ready && ready.currencies.length > 1 && (
          <SelectField<string>
            label="Currency of the ranking"
            value={ready.currency ?? ''}
            onChange={setCurrency}
            options={ready.currencies.map((code) => ({ value: code, label: code }))}
          />
        )}
      </Toolbar>
      <Load
        state={ranking}
        loadingLabel="Adding up the token use"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={
          filtered ? (
            <EmptyState title="No token use in this period">Choose other days.</EmptyState>
          ) : (
            <EmptyState
              title="No token use yet"
              action={<Button onClick={() => void navigate(toImport)}>Import token use</Button>}
            >
              Import the usage file of your AI service or of your own log. The app then shows which
              task costs the most, and so where a cheaper model could save money.
            </EmptyState>
          )
        }
      >
        {(data) => (
          <div className="nx-stack">
            <Summary ranking={data} />
            <Gaps ranking={data} projectId={projectId} onChanged={() => setRound(round + 1)} />
            <DataTable
              label={`Token use by ${group}`}
              columns={columns(group)}
              rows={data.items}
              rowId={(item) => item.name ?? ''}
              defaultSort={{ column: 'spend', direction: 'descending' }}
              onOpenRow={setOpened}
            />
          </div>
        )}
      </Load>
      <SidePanel
        open={opened !== null}
        title={opened ? nameOf(group, opened.name) : ''}
        size="large"
        onClose={() => setOpened(null)}
      >
        {opened && (
          <Rows
            query={{ project_id: projectId, [group]: opened.name ?? '', ...period }}
            item={opened}
            group={group}
          />
        )}
      </SidePanel>
    </div>
  );
}

function Summary({ ranking }: { ranking: Ranking }) {
  const { total } = ranking;
  return (
    <Card title={headline(ranking) ?? 'The spend is not known yet'}>
      <p>
        {spendOf(total)} for {plural(Number(total.requests), 'request', 'requests')},{' '}
        {formatCompact(Number(total.input_tokens))} input tokens and{' '}
        {formatCompact(Number(total.output_tokens))} output tokens, from{' '}
        {formatDate(total.first_day)} to {formatDate(total.last_day)}.
        {isCalculated(total) && ' A part of the spend is calculated from the price book.'}
      </p>
    </Card>
  );
}

function Gaps(props: { ranking: Ranking; projectId: string; onChanged: () => void }) {
  const { gaps } = props.ranking;
  const [choosing, setChoosing] = useState<string | null>(null);
  if (gaps.length === 0) return null;
  const unknown = gaps.filter((gap) => gap.basis === 'unknown');
  const shown = gaps.slice(0, 5);
  return (
    <Notice
      tone={unknown.length > 0 ? 'warn' : 'info'}
      title={
        unknown.length > 0
          ? `The spend of ${lines(sumLines(unknown))} is not known, and not in the numbers.`
          : `The spend of ${lines(sumLines(gaps))} is estimated.`
      }
    >
      <ul>
        {shown.map((gap) => (
          <li key={`${gap.model} ${gap.why}`}>
            {gap.model ? `“${gap.model}”` : 'No model name'}, {lines(gap.lines)}: {gap.text}{' '}
            {gap.model && (gap.why === 'no_price' || gap.why === 'several_prices') && (
              <Button variant="quiet" onClick={() => setChoosing(gap.model)}>
                {`Choose a price for “${gap.model}”`}
              </Button>
            )}
          </li>
        ))}
        {gaps.length > shown.length && <li>and {gaps.length - shown.length} more</li>}
      </ul>
      {choosing !== null && (
        <ChoosePrice
          model={choosing}
          projectId={props.projectId}
          onClose={() => setChoosing(null)}
          onChanged={props.onChanged}
        />
      )}
    </Notice>
  );
}

const sumLines = (gaps: ReadonlyArray<{ lines: number }>): number =>
  gaps.reduce((sum, gap) => sum + gap.lines, 0);

interface RowsQuery {
  project_id: string;
  first_day?: string;
  last_day?: string;
}

function Rows({ query, item, group }: { query: RowsQuery; item: Item; group: Group }) {
  const rows = useCursorRows<Row>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/fit/usage/rows', {
          params: { query: { ...query, cursor, limit } },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [JSON.stringify(query)],
  );
  return (
    <div className="nx-stack">
      <p>
        {spendOf(item)}, {plural(Number(item.requests), 'request', 'requests')}. One row is the use
        of one day, task, agent and model in one file.
      </p>
      <DataTable
        label="Token use by day"
        columns={ROW_COLUMNS.filter((column) => column.id !== group)}
        rows={rows}
        rowId={(row) => row.id}
      />
    </div>
  );
}

function columns(group: Group): Array<Column<Item>> {
  return [
    {
      id: 'name',
      header: GROUPS.find((it) => it.value === group)?.label ?? '',
      cell: (item) => nameOf(group, item.name),
      sortValue: (item) => nameOf(group, item.name),
      minWidth: 14,
      grow: 3,
    },
    {
      id: 'spend',
      header: 'Spend',
      cell: (item) => (isCalculated(item) ? `${spendOf(item)}, calculated` : spendOf(item)),
      sortValue: (item) => item.share_percent,
      align: 'end',
      minWidth: 10,
      grow: 2,
    },
    {
      id: 'share',
      header: 'Share of spend',
      cell: (item) =>
        item.share_percent === null ? 'no data' : `${formatNumber(item.share_percent)}%`,
      sortValue: (item) => item.share_percent,
      align: 'end',
      minWidth: 7,
    },
    {
      id: 'volume',
      header: 'Tokens',
      cell: (item) => formatCompact(Number(item.input_tokens) + Number(item.output_tokens)),
      sortValue: (item) => Number(item.input_tokens) + Number(item.output_tokens),
      align: 'end',
      minWidth: 7,
    },
    {
      id: 'ratio',
      header: 'Input for each output token',
      cell: (item) => (item.ratio === null ? 'no data' : formatNumber(Number(item.ratio))),
      sortValue: (item) => (item.ratio === null ? null : Number(item.ratio)),
      align: 'end',
      minWidth: 9,
    },
    {
      id: 'requests',
      header: 'Requests',
      cell: (item) =>
        item.lines_without_requests === item.lines ? 'no data' : whole(item.requests),
      sortValue: (item) => Number(item.requests),
      align: 'end',
      minWidth: 9,
    },
  ];
}

const ROW_COLUMNS: Array<Column<Row>> = [
  { id: 'day', header: 'Day', cell: (row) => formatDate(row.day), minWidth: 8 },
  { id: 'task', header: 'Task', cell: (row) => nameOf('task', row.task), minWidth: 9, grow: 2 },
  { id: 'agent', header: 'Agent', cell: (row) => nameOf('agent', row.agent), minWidth: 8 },
  { id: 'model', header: 'Model', cell: (row) => nameOf('model', row.model), minWidth: 9, grow: 2 },
  {
    id: 'requests',
    header: 'Requests',
    cell: (row) => whole(row.requests),
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'input',
    header: 'Input',
    cell: (row) => whole(row.input_tokens),
    align: 'end',
    minWidth: 7,
  },
  {
    id: 'output',
    header: 'Output',
    cell: (row) => `${whole(row.output_tokens)}${row.output_assumed ? ', assumed' : ''}`,
    align: 'end',
    minWidth: 7,
  },
  { id: 'spend', header: 'Spend', cell: (row) => money(row.spend), align: 'end', minWidth: 7 },
  { id: 'basis', header: 'Where it comes from', cell: basis, minWidth: 12, grow: 2 },
  {
    id: 'file',
    header: 'File and line',
    cell: (row) =>
      `${row.file_name}, ${row.first_line === row.last_line ? 'line' : 'from line'} ${whole(row.first_line)}`,
    minWidth: 12,
    grow: 2,
  },
];

const BASIS: Record<Schemas['UsageSpendBasis'], string> = {
  file: 'From the file',
  calculated: 'Tokens × list price',
  estimated: 'Estimated',
  unknown: 'Not known',
};

function basis(row: Row): string {
  return row.spend_note ? `${BASIS[row.spend_basis]}: ${row.spend_note}` : BASIS[row.spend_basis];
}
