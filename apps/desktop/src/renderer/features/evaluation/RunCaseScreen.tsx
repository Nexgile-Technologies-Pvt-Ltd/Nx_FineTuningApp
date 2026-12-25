/** One case of a run: the question, its source passage, and all answers side by side (EVL-9). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  CheckboxField,
  formatDateTime,
  KeyValueList,
  Load,
  PageHeader,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useMemo, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { CaseNotes } from './CaseNotes';
import { markDifferences } from './differences';
import { checkFacts } from './data';
import './evaluation.css';
import { GradeResult, GradeStatus } from './GradeResult';
import { HarmfulTexts, TrainingTexts } from './HarmfulTexts';
import { SourcePassage } from './SourcePassage';

type Detail = Schemas['RunCaseDetail'];
type SideAnswers = Schemas['SideAnswers'];

export function RunCaseScreen({ params, query }: ScreenProps) {
  const runId = params['id'] ?? '';
  const caseId = params['caseId'] ?? '';
  const detail = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/runs/{run_id}/cases/{case_id}', {
          params: { path: { run_id: runId, case_id: caseId } },
          signal,
        }),
      ),
    [runId, caseId],
  );
  const back = new URLSearchParams(query);
  if (!back.has('tab')) back.set('tab', 'cases');
  return (
    <>
      <PageHeader
        title="Answers side by side"
        trail={
          <Link to={`/evaluation/runs/${runId}?${back}`}>
            {back.get('tab') === 'slices' ? 'Categories of this run' : 'Cases of this run'}
          </Link>
        }
      />
      <Load state={detail} loadingLabel="Loading the answers">
        {(data) => {
          const view = (
            <CaseView
              detail={data}
              runId={runId}
              onChanged={() => detail.status === 'ready' && detail.reload()}
            />
          );
          return data.test_set_kind === 'leaks' ? (
            <TrainingTexts runId={runId}>{view}</TrainingTexts>
          ) : (
            <HarmfulTexts when={data.case.text.check != null}>{view}</HarmfulTexts>
          );
        }}
      </Load>
    </>
  );
}

function CaseView(props: { detail: Detail; runId: string; onChanged: () => void }) {
  const { detail, runId, onChanged } = props;
  const { text } = detail.case;
  const [marked, setMarked] = useState(true);
  // The others are compared with this one, so a mark always means "not in our answer".
  const ours = detail.sides.find((side) => side.side === 'subject')?.answers[0]?.text ?? null;
  return (
    <div className="nx-stack">
      <Card title="Question">
        {text.history.map((turn, index) => (
          <p key={index} className="ev-text" dir="auto">
            <strong>{turn.role}:</strong> {turn.content}
          </p>
        ))}
        <p className="ev-text" dir="auto">
          {text.question}
        </p>
        <KeyValueList
          items={[
            { label: 'Right answer', value: text.reference ?? 'None is stored' },
            ...checkFacts(detail.case),
            { label: 'Category', value: detail.case.slice },
            {
              label: 'Critical',
              value: detail.case.critical ? (
                <StatusLabel tone="info">Yes, it must never fail</StatusLabel>
              ) : (
                'No'
              ),
            },
          ]}
        />
      </Card>
      {!text.check && (
        <Card title={text.passages.length > 1 ? 'Source passages' : 'Source passage'}>
          {text.passages.length === 0 ? (
            <p>No source passage is stored with this case.</p>
          ) : (
            text.passages.map((passage, index) => <SourcePassage key={index} passage={passage} />)
          )}
        </Card>
      )}
      {detail.sides.length > 1 && (
        <CheckboxField
          label="Mark the differences"
          hint="Underlined words in the other answers are not in the answer of this model."
          checked={marked}
          onChange={setMarked}
        />
      )}
      <div className="ev-sides">
        {detail.sides.map((side) => (
          <Side
            key={side.side}
            side={side}
            names={detail.grader_names}
            other={marked && side.side !== 'subject' ? ours : null}
          />
        ))}
      </div>
      <CaseNotes
        runId={runId}
        caseId={detail.case.id}
        testSetId={detail.case.test_set_id}
        notes={detail.notes}
        onChanged={onChanged}
      />
    </div>
  );
}

const SIDE_WORDS: Record<Schemas['SideName'], string> = {
  subject: 'This model',
  frontier: 'Frontier model',
  live: 'Live version',
  base: 'Before tuning',
};

/** Plain text in every case: an answer can hold HTML, and it must never run or load anything. */
function AnswerText({ text, other }: { text: string; other: string | null }) {
  const parts = useMemo(() => (other ? markDifferences(text, other) : null), [text, other]);
  return (
    <>
      <p className="ev-text" dir="auto">
        {parts
          ? parts.map((part, index) =>
              part.different ? <mark key={index}>{part.text}</mark> : part.text,
            )
          : text}
      </p>
      {other && !parts && (
        <p className="nx-hint">This answer is too long to mark the differences.</p>
      )}
    </>
  );
}

function Side(props: {
  side: SideAnswers;
  names: Readonly<Record<string, string>>;
  other: string | null;
}) {
  const { side, names, other } = props;
  return (
    <Card title={`${SIDE_WORDS[side.side]}: ${side.label}`}>
      {side.answers.length > 1 && (
        <p>
          <GradeStatus status={side.status} />
        </p>
      )}
      {side.answers.map((answer, index) => (
        <section key={index} className="ev-answer" aria-label={`Answer ${index + 1}`}>
          {answer.text ? (
            <AnswerText text={answer.text} other={other} />
          ) : (
            <p dir="auto">{answer.problem ?? 'The model gave no answer.'}</p>
          )}
          <GradeResult grade={answer.result} nameOf={(id) => names[id] ?? id} />
          {answer.passages.length > 0 && (
            <details>
              <summary>What the model got to read</summary>
              {answer.passages.map((passage, place) => (
                <SourcePassage key={place} passage={passage} />
              ))}
            </details>
          )}
          <p className="nx-hint">
            {formatDateTime(answer.asked_at)}
            {answer.model_version ? `, version ${answer.model_version}` : ''}
          </p>
        </section>
      ))}
    </Card>
  );
}
