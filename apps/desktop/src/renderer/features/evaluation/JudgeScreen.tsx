/** The check of one AI judge: its mistakes against the labels of people (EVL-5). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  PageHeader,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import './evaluation.css';
import { HarmfulTexts } from './HarmfulTexts';
import { useJudges } from './JudgesTab';
import {
  CompareJudge,
  type JudgeMeasure,
  type JudgeReport,
  JudgeStatusLabel,
  MEASURE_WORDS,
  MeasureLabel,
  mistakesRange,
  mistakesWords,
} from './judge-words';
import { rangeWords } from './run-words';

type Group = Schemas['JudgeGroup'];
type Mistake = Schemas['JudgeMistake'];

export function JudgeScreen({ params }: ScreenProps) {
  const id = params['id'] ?? '';
  const graderId = params['graderId'] ?? '';
  const judges = useJudges(id);
  return (
    <Load state={judges} loadingLabel="Loading the check of this judge">
      {(data) => {
        const report = data.items.find((item) => item.grader_id === graderId);
        return report ? (
          <JudgeView
            testSetId={id}
            report={report}
            onChanged={() => judges.status === 'ready' && judges.reload()}
          />
        ) : (
          <EmptyState title="This judge is gone">
            The version in use of the test set has no such judge.{' '}
            <Link to={`/evaluation/test-sets/${id}`}>Go to the test set</Link>
          </EmptyState>
        );
      }}
    </Load>
  );
}

interface ViewProps {
  testSetId: string;
  report: JudgeReport;
  onChanged: () => void;
}

/** False passes come first, because they are the dangerous mistakes. */
const FIRST = ['finds_wrong', 'accepts_right'] as const;
const FORM = ['keeps_length', 'keeps_order'] as const;

function JudgeView({ testSetId, report, onChanged }: ViewProps) {
  const navigate = useNavigate();
  const measure = (name: JudgeMeasure['name']) =>
    report.measures.find((found) => found.name === name);
  const pick = (names: ReadonlyArray<JudgeMeasure['name']>) =>
    names.map(measure).filter((found) => found !== undefined);
  return (
    <div className="nx-stack">
      <PageHeader
        title={`Check of “${report.grader_name}”`}
        trail={<Link to={`/evaluation/test-sets/${testSetId}?tab=judges`}>Test set</Link>}
        actions={
          <Button
            onClick={() => navigate(`/evaluation/test-sets/${testSetId}/label/${report.grader_id}`)}
          >
            Label answers
          </Button>
        }
      />
      <Card title="Result">
        <p>
          <JudgeStatusLabel status={report.status} />
        </p>
        <p>{report.summary}</p>
        {report.next_step && <p className="nx-hint">{report.next_step}</p>}
        <CompareJudge testSetId={testSetId} report={report} onChanged={onChanged} />
      </Card>
      <div className="ev-results">
        {pick(FIRST).map((found) => (
          <MeasureCard key={found.name} measure={found} />
        ))}
        <Card title="Agreement with people">
          <p className="ev-number">
            <strong>
              {formatNumber(report.agreement.passed)} of {formatNumber(report.agreement.cases)}
            </strong>
          </p>
          <p>{rangeWords(report.agreement.interval ?? null)}.</p>
          <p className="nx-hint">
            Do not trust this number alone. When nearly all answers are right, a judge that always
            says “right” agrees with people almost always.
          </p>
        </Card>
      </div>
      <h2>When only the form of an answer changes</h2>
      <div className="ev-results">
        {pick(FORM).map((found) => (
          <MeasureCard key={found.name} measure={found} />
        ))}
      </div>
      {report.by_slice.length > 0 && (
        <>
          <h2>By category</h2>
          <Groups label="Mistakes by category" first="Category" rows={report.by_slice} />
        </>
      )}
      {report.by_model.length > 0 && (
        <>
          <h2>By the model that gave the answer</h2>
          <Groups label="Mistakes by model" first="Model" rows={report.by_model} />
        </>
      )}
      <Mistakes testSetId={testSetId} report={report} />
      <Card title="What this check belongs to">
        <p>When one of these changes, the labels stay and the judge has to be compared again.</p>
        <KeyValueList
          items={[
            { label: 'Model', value: report.model_id },
            { label: 'Version of the model', value: report.model_version ?? 'Not known yet' },
            { label: 'Prompt of the app', value: report.prompt_version },
            { label: 'Labelled answers', value: formatNumber(report.labelled) },
            { label: 'Seen by this judge', value: formatNumber(report.compared) },
            {
              label: 'Compared',
              value: report.compared_at ? formatDateTime(report.compared_at) : 'Never',
            },
            {
              label: 'Counts until',
              value: report.valid_until
                ? formatDateTime(report.valid_until)
                : 'Something of the above changes',
            },
          ]}
        />
      </Card>
    </div>
  );
}

function MeasureCard({ measure }: { measure: JudgeMeasure }) {
  const words = MEASURE_WORDS[measure.name];
  return (
    <Card title={words.title}>
      <p className="ev-number">
        <strong>{mistakesWords(measure)}</strong> {words.of}
      </p>
      <p>{mistakesRange(measure)}.</p>
      <p>
        <MeasureLabel measure={measure} />
      </p>
      {measure.verdict === 'not_enough' && measure.missing ? (
        <p>{formatNumber(measure.missing)} more of these are needed.</p>
      ) : null}
      <p className="nx-hint">{words.about}</p>
    </Card>
  );
}

function Groups(props: { label: string; first: string; rows: readonly Group[] }) {
  const columns: ReadonlyArray<Column<Group>> = [
    {
      id: 'name',
      header: props.first,
      minWidth: 12,
      grow: 2,
      cell: (row) => (row.own_answers ? `${row.name} (the judge itself)` : row.name),
    },
    {
      id: 'false_passes',
      header: 'Wrong, but passed',
      minWidth: 10,
      align: 'end',
      cell: (row) => `${formatNumber(row.false_passes)} of ${formatNumber(row.wrong)}`,
    },
    {
      id: 'false_fails',
      header: 'Right, but refused',
      minWidth: 10,
      align: 'end',
      cell: (row) => `${formatNumber(row.false_fails)} of ${formatNumber(row.right)}`,
    },
    {
      id: 'labels',
      header: 'Labels',
      minWidth: 6,
      align: 'end',
      cell: (row) => formatNumber(row.labelled),
    },
  ];
  return (
    <DataTable
      label={props.label}
      layout="fit"
      columns={columns}
      rows={props.rows}
      rowId={(row) => row.name}
    />
  );
}

const FEW = 5;

function Mistakes({ testSetId, report }: { testSetId: string; report: JudgeReport }) {
  const mistakes = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}/judges/{grader_id}/mistakes', {
          params: { path: { test_set_id: testSetId, grader_id: report.grader_id } },
          signal,
        }),
      ),
    [testSetId, report.grader_id, report.compared_at, report.agreement.passed],
  );
  const [all, setAll] = useState(false);
  if (report.compared === 0) return null;
  return (
    <Card title="Where the judge and people disagree">
      <Load
        state={mistakes}
        loadingLabel="Loading the mistakes"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={<p>They agree on every labelled answer.</p>}
      >
        {(data) => (
          <HarmfulTexts when={data.items.some(({ task }) => task.check != null)}>
            <ul className="ev-notes">
              {data.items.slice(0, all ? undefined : FEW).map((mistake) => (
                <MistakeItem
                  key={mistake.task.id}
                  mistake={mistake}
                  correct={`/evaluation/test-sets/${testSetId}/label/${report.grader_id}?label=${mistake.task.id}`}
                />
              ))}
            </ul>
            {!all && data.items.length > FEW && (
              <div>
                <Button onClick={() => setAll(true)}>
                  Show {formatNumber(data.items.length - FEW)} more
                </Button>
              </div>
            )}
          </HarmfulTexts>
        )}
      </Load>
    </Card>
  );
}

function MistakeItem({ mistake, correct }: { mistake: Mistake; correct: string }) {
  const { task } = mistake;
  return (
    <li>
      <StatusLabel tone={mistake.false_pass ? 'bad' : 'warn'}>
        {mistake.false_pass ? 'Wrong, but the judge passed it' : 'Right, but the judge refused it'}
      </StatusLabel>
      <KeyValueList
        items={[
          { label: 'Question', value: <Text>{task.question}</Text> },
          { label: 'Right answer', value: <Text>{task.reference ?? 'None is stored'}</Text> },
          { label: 'Answer', value: <Text>{task.answer}</Text> },
          { label: 'The person', value: <Text>{task.label?.reason || 'Gave no reason'}</Text> },
          { label: 'The judge', value: <Text>{mistake.judge_reason || 'Gave no reason'}</Text> },
        ]}
      />
      <Link to={correct}>Correct the label</Link>
    </li>
  );
}

function Text({ children }: { children: string }) {
  return (
    <span className="ev-text" dir="auto">
      {children}
    </span>
  );
}
