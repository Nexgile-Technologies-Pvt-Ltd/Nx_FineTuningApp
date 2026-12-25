/** How often the answers of a project were right (FIT-15), and every answer behind the numbers. */
import { unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDate,
  formatNumber,
  Load,
  PageHeader,
  plural,
  SidePanel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { useLiveReload } from '../../../app/live';
import { NoProject } from '../project';
import { VERDICTS } from '../verdict/words';
import { TOPICS } from '../watch/words';
import { Outcome, ReviewView } from './ReviewView';
import { type Counts, GROUPS, type Report, type Review, shareOf } from './words';

export function ReviewsScreen({ projectId }: ScreenProps) {
  return (
    <div className="nx-stack">
      <PageHeader title="How often the fit check was right">
        Each answer is checked against what was measured after it.
      </PageHeader>
      {projectId ? <OfProject projectId={projectId} /> : <NoProject what="This report" />}
    </div>
  );
}

function OfProject({ projectId }: { projectId: string }) {
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/fit/reviews', { params: { query: { project_id: projectId } }, signal }),
      ),
    [projectId],
  );
  useLiveReload(TOPICS, found.reload);
  return (
    <Load
      state={found}
      loadingLabel="Loading the checked answers"
      isEmpty={(report) => report.reviews.length === 0}
      whenEmpty={
        <EmptyState title="The fit check has given no answer in this project yet">
          Open “Fit check”, choose a model line and answer the questions. The app checks each answer
          90 days later.
        </EmptyState>
      }
    >
      {(report) => (
        <div className="nx-stack">
          {report.rules.map((rules) => (
            <OfRules key={rules.rules_version} rules={rules} least={report.least_cases} />
          ))}
          <Answers reviews={report.reviews} />
          <Method days={report.check_after_days} least={report.least_cases} />
        </div>
      )}
    </Load>
  );
}

const columnsOf = (least: number): ReadonlyArray<Column<Counts>> => [
  {
    id: 'group',
    header: 'Answers',
    grow: 3,
    cell: (it) => (
      <>
        <span>{GROUPS[it.group].label}</span>
        <span className="nx-hint fit-hint">{GROUPS[it.group].about}</span>
      </>
    ),
  },
  { id: 'right', header: 'Right', align: 'end', cell: (it) => formatNumber(it.right) },
  { id: 'wrong', header: 'Wrong', align: 'end', cell: (it) => formatNumber(it.wrong) },
  {
    id: 'open',
    header: 'Cannot be judged',
    align: 'end',
    cell: (it) => formatNumber(it.cannot_be_judged),
  },
  { id: 'share', header: 'How often right', grow: 2, cell: (it) => shareOf(it, least) },
];

function OfRules({ rules, least }: { rules: Report['rules'][number]; least: number }) {
  const name = `Rules, version ${rules.rules_version}${rules.is_current ? ' (in use now)' : ''}`;
  return (
    <Card title={name}>
      {rules.groups.length > 0 && (
        <DataTable
          label={name}
          layout="fit"
          columns={columnsOf(least)}
          rows={rules.groups}
          rowId={(it) => it.group}
        />
      )}
      {rules.waiting > 0 && (
        <p>
          {plural(rules.waiting, 'answer is', 'answers are')} not checked yet, so{' '}
          {rules.waiting === 1 ? 'it does' : 'they do'} not count.
        </p>
      )}
    </Card>
  );
}

/** The day alone. The panel of an answer has the time. */
const dayOf = (iso: string) => formatDate(iso.slice(0, 10));

const ANSWERS: ReadonlyArray<Column<Review>> = [
  { id: 'line', header: 'Model line', grow: 2, cell: (it) => it.line_name },
  { id: 'answer', header: 'Answer', grow: 2, cell: (it) => VERDICTS[it.verdict] },
  { id: 'at', header: 'Given', grow: 2, cell: (it) => dayOf(it.decided_at) },
  {
    id: 'check',
    header: 'Checked',
    grow: 2,
    cell: (it) => (it.checked_at ? dayOf(it.checked_at) : `Due ${dayOf(it.check_at)}`),
  },
  { id: 'outcome', header: 'Result', grow: 2, cell: (it) => <Outcome review={it} /> },
  { id: 'why', header: 'Because', grow: 4, cell: (it) => it.reason },
];

function Answers({ reviews }: { reviews: Review[] }) {
  const [opened, setOpened] = useState<Review | null>(null);
  return (
    <Card title="Every answer">
      <DataTable
        label="Every answer"
        layout="fit"
        columns={ANSWERS}
        rows={reviews}
        rowId={(it) => it.verdict_id}
        onOpenRow={setOpened}
      />
      <SidePanel
        open={opened !== null}
        size="large"
        title={opened ? `${opened.line_name}: ${VERDICTS[opened.verdict]}` : ''}
        onClose={() => setOpened(null)}
      >
        {opened && <Opened key={opened.verdict_id} verdictId={opened.verdict_id} />}
      </SidePanel>
    </Card>
  );
}

function Opened({ verdictId }: { verdictId: string }) {
  const params = { path: { verdict_id: verdictId } };
  const found = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/fit/verdicts/{verdict_id}/review', { params, signal })),
    [verdictId],
  );
  return (
    <Load state={found} loadingLabel="Loading what was expected and measured">
      {(details) => <ReviewView details={details} />}
    </Load>
  );
}

function Method({ days, least }: { days: number; least: number }) {
  return (
    <Card title="How an answer is checked">
      <ul>
        <li>
          The app checks an answer {days} days after it was given, or when a different answer takes
          its place. The result never changes afterwards.
        </li>
        <li>
          “Fine-tune” and “Distil” were right when the tuned model passes its test and saves money
          after all costs.
        </li>
        <li>
          A “no” was right when a later test shows that its advice works, or when the volume stayed
          below break-even. When nobody measured that, it cannot be judged.
        </li>
        <li>
          The percentage is right answers of all that were right or wrong. With fewer than {least}{' '}
          of them there is none, because one case would change it too much.
        </li>
        <li>
          Overruled answers, lines that were stopped early and older versions of the rules are never
          added up with the others.
        </li>
      </ul>
    </Card>
  );
}
