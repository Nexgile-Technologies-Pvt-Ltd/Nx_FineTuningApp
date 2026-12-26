/** The answers of the teacher: how far they are, what was left out and why, and what to decide. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatMoney,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  plural,
  Progress,
  SidePanel,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { Chart, downloadFile } from '@nexgile/ui/charts';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { useFirstOpenPath } from '../../app/open-paths';
import { AnswersTable } from './AnswersTable';
import { Contradictions } from './Contradictions';
import {
  type AnswersView,
  big,
  type LostPrompt,
  type Run,
  useAction,
  useNextStep,
  type Why,
} from './data';
import { lengthsChart } from './lengths';
import { promptsInWords, WHY } from './words';
import { WhatNow } from './WhatNow';

export function AnswersPart({ run, onChanged }: { run: Run; onChanged: () => void }) {
  const answers = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/distill/runs/{run_id}/answers', {
          params: { path: { run_id: run.id } },
          signal,
        }),
      ),
    [run.id],
  );
  useNextStep(run, answers.reload);
  useLiveReload(['distill.run', 'jobs.changed'], answers.reload);
  return (
    <Card title={run.teachers.length > 1 ? 'Answers of the teachers' : 'Answers of the teacher'}>
      <Load state={answers} loadingLabel="Loading the answers">
        {(data) => (
          <Details
            run={run}
            answers={data}
            onChanged={() => {
              answers.reload();
              onChanged();
            }}
          />
        )}
      </Load>
    </Card>
  );
}

function Details(props: { run: Run; answers: AnswersView; onChanged: () => void }) {
  const { run, answers, onChanged } = props;
  const [open, setOpen] = useState<Why | 'kept' | 'lost' | 'pairs' | null>(null);
  return (
    <div className="nx-stack">
      <WhatNow run={run} answers={answers} onChanged={onChanged} />
      <Progress
        label="Answers that are there"
        value={answers.total === 0 ? null : answers.there / answers.total}
        detail={`${formatNumber(answers.there)} of ${formatNumber(answers.total)}`}
      />
      {answers.there > 0 && <Counts answers={answers} onOpen={setOpen} />}
      {answers.prompts_without_answer > 0 && (
        <Notice
          tone="warn"
          title={`${promptsInWords(answers.prompts_without_answer)} without any answer`}
          action={
            <Button size="small" onClick={() => setOpen('lost')}>
              Show these prompts
            </Button>
          }
        >
          The student learns nothing about them. An expert can answer them, or another teacher.
        </Notice>
      )}
      {answers.rows !== null && answers.rows.contradictions > 0 && (
        <Notice
          tone="warn"
          title={`${plural(answers.rows.contradictions, 'pair', 'pairs')} of answers from two teachers may contradict each other`}
          action={
            <Button size="small" onClick={() => setOpen('pairs')}>
              Show these answers
            </Button>
          }
        >
          They answer nearly the same question, and the student learned from both. Give such prompts
          one category, so that one teacher answers them.
        </Notice>
      )}
      {answers.lengths && answers.lengths.parts.length > 1 && (
        <Chart
          chart={lengthsChart}
          data={{ run, lengths: answers.lengths, experts: answers.experts }}
        />
      )}
      <Facts run={run} answers={answers} />
      <SidePanel
        open={open !== null}
        size="large"
        title={
          open === 'lost'
            ? 'Prompts without any answer'
            : open === 'pairs'
              ? 'Answers that may contradict each other'
              : open === 'kept'
                ? 'Answers that the student learns from'
                : `Left out: ${open === null ? '' : WHY[open].name.toLowerCase()}`
        }
        onClose={() => setOpen(null)}
      >
        {open === 'lost' && <LostPrompts run={run} />}
        {open === 'pairs' && <Contradictions run={run} />}
        {open !== null && open !== 'lost' && open !== 'pairs' && (
          <AnswersTable run={run} filter={open === 'kept' ? { kept: true } : { why: open }} />
        )}
      </SidePanel>
    </div>
  );
}

interface CountRow {
  id: Why | 'kept' | 'open' | 'total';
  name: string;
  about: string;
  count: number;
  share: number;
}

/** Every answer is in exactly one row, so the rows add up to the last one. */
function Counts(props: { answers: AnswersView; onOpen: (what: Why | 'kept') => void }) {
  const { answers, onOpen } = props;
  const row = (id: CountRow['id'], name: string, about: string, count: number): CountRow => ({
    id,
    name,
    about,
    count,
    share: count / answers.total,
  });
  const missing = answers.total - answers.there;
  const rows = [
    row('kept', 'Kept', 'The student learns from them.', answers.kept),
    ...answers.rejected.map((it) => row(it.why, WHY[it.why].name, WHY[it.why].about, it.count)),
    ...(missing > 0 ? [row('open', 'Not there yet', '', missing)] : []),
    row('total', 'Together', '', answers.total),
  ];
  const columns: Column<CountRow>[] = [
    {
      id: 'name',
      header: 'What became of them',
      minWidth: 14,
      grow: 3,
      cell: (it) => (
        <>
          {it.id === 'total' ? <strong>{it.name}</strong> : it.name}
          <div className="nx-hint">{it.about}</div>
        </>
      ),
    },
    {
      id: 'count',
      header: 'Answers',
      align: 'end',
      minWidth: 6,
      cell: (it) => formatNumber(it.count),
    },
    {
      id: 'share',
      header: 'Share',
      align: 'end',
      minWidth: 6,
      cell: (it) => formatShare(it.share),
    },
    {
      id: 'open',
      header: 'Look at them',
      minWidth: 8,
      cell: ({ id, name, count }) =>
        id === 'total' || id === 'open' || id === 'not_asked' || count === 0 ? null : (
          <Button
            size="small"
            variant="quiet"
            aria-label={`Show: ${name}`}
            onClick={() => onOpen(id)}
          >
            Show
          </Button>
        ),
    },
  ];
  return (
    <DataTable
      label="What became of the answers"
      layout="fit"
      columns={columns}
      rows={rows}
      rowId={(it) => it.id}
    />
  );
}

/** The results of `datasets` for rows that stay. It leaves out what no passage supports. */
const CHECKED = [
  { result: 'passed', words: 'supported' },
  {
    result: 'unsure',
    words: 'without a wrong number, date or name, and not confirmed by a model',
  },
  { result: 'review', words: 'for a person to look at' },
] as const;

function Facts({ run, answers }: { run: Run; answers: AnswersView }) {
  const openPath = useFirstOpenPath();
  const { rows, experts } = answers;
  const items = [
    {
      label: 'Tokens so far',
      value: `${formatNumber(big(answers.input_tokens))} read, ${formatNumber(big(answers.output_tokens))} written`,
    },
    {
      label: 'Cost of the answers so far',
      value:
        answers.cost_micros === null || answers.currency === null
          ? 'not known, because a price is missing'
          : formatMoney(Number(answers.cost_micros), answers.currency),
    },
    ...(answers.with_reasoning > 0
      ? [
          {
            label: 'With reasoning steps',
            value: plural(answers.with_reasoning, 'answer', 'answers'),
          },
        ]
      : []),
    ...(experts
      ? [
          {
            label: 'Rows of experts',
            value: `${plural(experts.rows, 'row', 'rows')} from “${experts.name}”${experts.weight > 1 ? `, each counts ${experts.weight} times` : ''}`,
          },
        ]
      : []),
    ...(rows
      ? [
          {
            label: 'In the dataset',
            value: `${plural(rows.teacher_rows, 'row', 'rows')} of the ${run.teachers.length > 1 ? 'teachers' : 'teacher'}${rows.expert_rows > 0 ? `, and ${plural(rows.expert_rows, 'row', 'rows')} of experts that stand there ${formatNumber(rows.expert_copies)} times in all` : ''}`,
          },
          {
            label: 'Check against the passages',
            value: [
              ...CHECKED.flatMap(({ result, words }) => {
                const count = answers.support[result] ?? 0;
                return count > 0 ? [`${formatNumber(count)} ${words}`] : [];
              }),
              ...(answers.left_to_check > 0
                ? [`${formatNumber(answers.left_to_check)} still to check`]
                : []),
              ...(answers.without_passage > 0
                ? [
                    `${formatNumber(answers.without_passage)} not checked, because they cite no passage`,
                  ]
                : []),
            ].join(', '),
          },
        ]
      : []),
  ];
  const lost = rows ? rows.experts_in_test_data + rows.experts_not_supported : 0;
  return (
    <>
      <KeyValueList items={items} />
      {rows !== null && lost > 0 && (
        <Notice
          tone="warn"
          title={`${plural(lost, 'row of an expert was', 'rows of experts were')} left out`}
        >
          {[
            rows.experts_in_test_data > 0 &&
              `${formatNumber(rows.experts_in_test_data)} because the test set asks the same.`,
            rows.experts_not_supported > 0 &&
              `${formatNumber(rows.experts_not_supported)} because the passages that they cite do not support them.`,
          ]
            .filter(Boolean)
            .join(' ')}
        </Notice>
      )}
      <div className="ds-actions">
        {run.dataset_version_id !== null && openPath('/datasets/versions/:id') && (
          <Link to={`/datasets/versions/${run.dataset_version_id}`}>Open the dataset version</Link>
        )}
        {run.training_run_id !== null && openPath('/training/runs/:id') && (
          <Link to={`/training/runs/${run.training_run_id}`}>Open the training run</Link>
        )}
      </div>
    </>
  );
}

const LOST_COLUMNS: ReadonlyArray<Column<LostPrompt>> = [
  { id: 'number', header: 'Prompt', minWidth: 5, grow: 0, cell: (it) => formatNumber(it.number) },
  { id: 'text', header: 'Text', minWidth: 16, grow: 3, cell: (it) => it.prompt },
  {
    id: 'why',
    header: 'What happened to its answers',
    minWidth: 14,
    grow: 2,
    cell: (it) =>
      it.reasons.map((one) => `${WHY[one.why].name}: ${formatNumber(one.count)}`).join(', '),
  },
];

function LostPrompts({ run }: { run: Run }) {
  const save = useAction();
  const path = { run_id: run.id };
  const rows = useCursorRows<LostPrompt>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/distill/runs/{run_id}/answers/prompts-without-answer', {
          params: { path, query: { limit, after: Number(cursor ?? 0) } },
          signal,
        }),
      );
      return {
        items: page.items,
        nextCursor: page.next_after === null ? null : String(page.next_after),
      };
    },
    [run.id],
  );
  return (
    <div className="nx-stack">
      <p>
        Save them as a file, and add them again as prompts for another teacher, or give them to an
        expert.
      </p>
      <div className="ds-actions">
        <Button
          icon="download"
          busy={save.busy}
          onClick={() =>
            void save.run(async () => {
              const text = await unwrap(
                engine.GET('/api/v1/distill/runs/{run_id}/answers/prompts-without-answer/file', {
                  params: { path },
                  parseAs: 'text',
                }),
              );
              await downloadFile(
                'prompts-without-answer.jsonl',
                new Blob([text], { type: 'application/x-ndjson' }),
              );
            })
          }
        >
          Save as a file
        </Button>
      </div>
      {save.problem && <ErrorState problem={save.problem} compact />}
      <DataTable
        label="Prompts without any answer"
        columns={LOST_COLUMNS}
        rows={rows}
        rowId={(it) => String(it.number)}
        whenEmpty={<EmptyState title="Every prompt has an answer">Nothing was lost.</EmptyState>}
      />
    </div>
  );
}
