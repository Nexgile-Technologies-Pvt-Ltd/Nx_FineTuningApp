/** Which graders of a test set need people: AI judges that have to be checked, and experts. */
import { unwrap } from '@nexgile/api-client';
import { Button, Card, EmptyState, KeyValueList, Load, useRequest } from '@nexgile/ui';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { VersionInfo } from './data';
import { isComparing, type JudgeReport, JudgeStatusLabel } from './judge-words';
import { useFollow } from './useRun';

export function useJudges(testSetId: string) {
  const judges = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}/judges', {
          params: { path: { test_set_id: testSetId } },
          signal,
        }),
      ),
    [testSetId],
  );
  useFollow(
    judges.status === 'ready' && !judges.refreshing && judges.data.items.some(isComparing),
    judges.status === 'ready' ? judges.reload : null,
  );
  return judges;
}

export function JudgesTab({ info }: { info: VersionInfo }) {
  const testSetId = info.test_set.id;
  const judges = useJudges(testSetId);
  const experts = info.graders.filter((grader) => grader.kind === 'human');
  return (
    <div className="nx-stack">
      <p>
        An AI judge makes mistakes too. Its result counts for a release only after it was compared
        with what people say about the same answers.
      </p>
      <Load
        state={judges}
        loadingLabel="Loading the judges"
        isEmpty={(data) => data.items.length === 0 && experts.length === 0}
        whenEmpty={
          <EmptyState title="Nothing to check here">
            No grader of the version in use is an AI judge or a person.
          </EmptyState>
        }
      >
        {(data) => (
          <>
            {data.items.map((report) => (
              <JudgeCard key={report.grader_id} testSetId={testSetId} report={report} />
            ))}
            {experts.map((grader) => (
              <ExpertCard
                key={grader.id}
                testSetId={testSetId}
                graderId={grader.id}
                name={grader.name || 'A person'}
              />
            ))}
          </>
        )}
      </Load>
    </div>
  );
}

function JudgeCard({ testSetId, report }: { testSetId: string; report: JudgeReport }) {
  const navigate = useNavigate();
  const path = `/evaluation/test-sets/${testSetId}`;
  return (
    <Card
      title={report.grader_name}
      actions={
        <>
          <Button size="small" onClick={() => navigate(`${path}/label/${report.grader_id}`)}>
            Label answers
          </Button>
          <Button size="small" onClick={() => navigate(`${path}/judges/${report.grader_id}`)}>
            Open the check
          </Button>
        </>
      }
    >
      <p>
        <JudgeStatusLabel status={report.status} />
      </p>
      <p dir="auto">{report.summary}</p>
      {report.next_step && <p className="nx-hint">{report.next_step}</p>}
      <KeyValueList
        items={[
          { label: 'Model', value: report.model_id },
          { label: 'Labelled answers', value: String(report.labelled) },
        ]}
      />
    </Card>
  );
}

function ExpertCard(props: { testSetId: string; graderId: string; name: string }) {
  const navigate = useNavigate();
  return (
    <Card
      title={props.name}
      actions={
        <Button
          size="small"
          onClick={() =>
            navigate(`/evaluation/test-sets/${props.testSetId}/label/${props.graderId}`)
          }
        >
          Label answers
        </Button>
      }
    >
      <p>
        A person decides. Until somebody has looked, an answer does not count as passed. A label
        also changes the result of runs that have finished.
      </p>
    </Card>
  );
}
