import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  Tabs,
  toProblem,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import {
  type Doubt,
  type Doubted,
  decideDoubts,
  type Grader,
  loadDoubts,
  loadGraders,
} from './failures';
import { address, NoProject, projectOf } from './project';
import './traces.css';

const columns: Array<Column<Doubted>> = [
  {
    id: 'question',
    header: 'Question',
    cell: (row) => <span dir="auto">{row.question || 'No text'}</span>,
    minWidth: 11,
    grow: 3,
  },
  {
    id: 'answer',
    header: 'Answer',
    cell: (row) => <span dir="auto">{row.answer}</span>,
    minWidth: 11,
    grow: 3,
  },
  { id: 'grader', header: 'Grader', cell: (row) => row.grader, minWidth: 9 },
  {
    id: 'note',
    header: 'Why it is wrong',
    cell: (row) => <span dir="auto">{row.note ?? 'No reason'}</span>,
    minWidth: 11,
    grow: 2,
  },
  {
    id: 'who',
    header: 'Sent by',
    cell: (row) =>
      row.doubted_by && row.doubted_at
        ? `${row.doubted_by}, ${formatDateTime(row.doubted_at)}`
        : '',
    minWidth: 14,
  },
];

const TABS: ReadonlyArray<{ id: Doubt; label: string; count: 'waiting' | 'wrong' | 'right' }> = [
  { id: 'waiting', label: 'Waiting', count: 'waiting' },
  { id: 'grader_wrong', label: 'The grader was wrong', count: 'wrong' },
  { id: 'grader_right', label: 'The grader was right', count: 'right' },
];

const EMPTY: Record<Doubt, string> = {
  waiting: 'No doubt waits',
  grader_wrong: 'No grader was wrong',
  grader_right: 'No doubt was turned down',
};

/** Failures of a grader, for the people who write the tests. */
export function DoubtsScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  return projectId ? <Doubts projectId={projectId} /> : <NoProject />;
}

function Doubts({ projectId }: { projectId: string }) {
  const navigate = useNavigate();
  const mayDecide = useRights()('set_rules', projectId);
  const graders = useRequest((signal) => loadGraders(projectId, signal), [projectId]);
  const [shown, setShown] = useState<Doubt>('waiting');
  const rows = useCursorRows<Doubted>((at) => loadDoubts(projectId, shown, at), [projectId, shown]);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState<boolean | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function decide(isWrong: boolean) {
    setBusy(isWrong);
    setProblem(null);
    try {
      await decideDoubts(projectId, [...selected], isWrong);
      announce('Your answer was saved.');
      setSelected(new Set());
      graders.reload();
      rows.reload();
    } catch (error) {
      setProblem(toProblem(error));
    }
    setBusy(null);
  }

  const answer = (isWrong: boolean, words: string) => (
    <Button size="small" busy={busy === isWrong} onClick={() => void decide(isWrong)}>
      {words}
    </Button>
  );
  const found = graders.status === 'ready' ? graders.data : [];
  return (
    <div className="nx-stack">
      <PageHeader
        title="Doubts about graders"
        trail={<Link to={address('/themes', projectId)}>What goes wrong</Link>}
      >
        A grader found these answers bad, and somebody thinks that they are good. Then the grader
        needs a repair, and not the model. The people who write the tests decide.
      </PageHeader>
      <Load state={graders} loadingLabel="Loading the graders">
        {(all) => (all.length > 0 ? <Graders graders={all} projectId={projectId} /> : null)}
      </Load>
      {!mayDecide && (
        <Notice tone="info" title="You can read this, and not decide">
          The answer comes from a person who may write the tests and the rules for a release.
        </Notice>
      )}
      {problem && <ErrorState problem={problem} compact />}
      <Tabs<Doubt>
        label="Doubts"
        active={shown}
        onChange={(next) => {
          setSelected(new Set());
          setShown(next);
        }}
        tabs={TABS.map(({ id, label, count }) => ({
          id,
          label,
          note: formatNumber(found.reduce((sum, it) => sum + it[count], 0)),
        }))}
      >
        <DataTable
          label={TABS.find((it) => it.id === shown)?.label ?? ''}
          columns={columns}
          rows={rows}
          rowId={(row) => row.id}
          onOpenRow={(row) => navigate(address(`/items/${row.id}`, projectId))}
          {...(mayDecide
            ? {
                selected,
                onSelectedChange: setSelected,
                selectionActions: (
                  <>
                    {shown !== 'grader_wrong' && answer(true, 'The grader is wrong')}
                    {shown !== 'grader_right' && answer(false, 'The grader is right')}
                  </>
                ),
              }
            : {})}
          whenEmpty={
            <EmptyState title={EMPTY[shown]}>
              Somebody sends an answer here from a theme or from the page of a trace.
            </EmptyState>
          }
        />
      </Tabs>
    </div>
  );
}

function Graders({ graders, projectId }: { graders: readonly Grader[]; projectId: string }) {
  return (
    <Card title="How often a grader was wrong">
      <div className="traces-scroll">
        <table className="traces-numbers">
          <thead>
            <tr>
              <td />
              <th scope="col">Answers graded</th>
              <th scope="col">Found bad</th>
              <th scope="col">Was wrong</th>
              <th scope="col">Was right</th>
              <th scope="col">Waiting</th>
            </tr>
          </thead>
          <tbody>
            {graders.map((it) => (
              <tr key={it.grader}>
                <th scope="row" dir="auto">
                  {it.name}
                </th>
                <td>{formatNumber(it.graded)}</td>
                <td>{formatNumber(it.bad)}</td>
                <td>{formatNumber(it.wrong)}</td>
                <td>{formatNumber(it.right)}</td>
                <td>{formatNumber(it.waiting)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {graders.some((it) => it.wrong > 0) && (
        <p>
          {plural(
            graders.reduce((sum, it) => sum + it.wrong, 0),
            'answer was',
            'answers were',
          )}{' '}
          graded wrongly. Compare the judge with people again in its{' '}
          <Link to={`/evaluation?project=${encodeURIComponent(projectId)}`}>test set</Link>, or
          change its words.
        </p>
      )}
    </Card>
  );
}
