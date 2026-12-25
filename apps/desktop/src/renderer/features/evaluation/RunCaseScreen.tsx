/** One case of a run: the question, its source passage, and all answers side by side (EVL-9). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  formatDateTime,
  KeyValueList,
  Load,
  PageHeader,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import './evaluation.css';
import { GradeResult, GradeStatus } from './GradeResult';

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
  back.set('tab', 'cases');
  return (
    <>
      <PageHeader
        title="Answers side by side"
        trail={<Link to={`/evaluation/runs/${runId}?${back}`}>Cases of this run</Link>}
      />
      <Load state={detail} loadingLabel="Loading the answers">
        {(data) => <CaseView detail={data} />}
      </Load>
    </>
  );
}

function CaseView({ detail }: { detail: Detail }) {
  const { text } = detail.case;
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
      <div className="ev-sides">
        {detail.sides.map((side) => (
          <Side key={side.side} side={side} names={detail.grader_names} />
        ))}
      </div>
    </div>
  );
}

const SIDE_WORDS: Record<Schemas['SideName'], string> = {
  subject: 'This model',
  frontier: 'Frontier model',
  live: 'Live version',
};

function Side({ side, names }: { side: SideAnswers; names: Readonly<Record<string, string>> }) {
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
            <p className="ev-text" dir="auto">
              {answer.text}
            </p>
          ) : (
            <p dir="auto">{answer.problem ?? 'The model gave no answer.'}</p>
          )}
          <GradeResult grade={answer.result} nameOf={(id) => names[id] ?? id} />
          <p className="nx-hint">
            {formatDateTime(answer.asked_at)}
            {answer.model_version ? `, version ${answer.model_version}` : ''}
          </p>
        </section>
      ))}
    </Card>
  );
}
