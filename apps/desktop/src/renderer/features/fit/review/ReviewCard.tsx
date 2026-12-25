/** Was the newest answer of a model line right? */
import { unwrap } from '@nexgile/api-client';
import { Button, Card, Load, useRequest } from '@nexgile/ui';
import { useNavigate } from 'react-router';
import { engine } from '../../../app/engine';
import { ReviewView } from './ReviewView';

export function ReviewCard({ verdictId, projectId }: { verdictId: string; projectId: string }) {
  const navigate = useNavigate();
  const params = { path: { verdict_id: verdictId } };
  const found = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/fit/verdicts/{verdict_id}/review', { params, signal })),
    [verdictId],
  );
  return (
    <Card
      title="Was the answer right?"
      actions={
        <Button onClick={() => void navigate(reportOf(projectId))}>
          All answers of the project
        </Button>
      }
    >
      <Load state={found} loadingLabel="Comparing the answer with what was measured">
        {(details) => <ReviewView details={details} />}
      </Load>
    </Card>
  );
}

export const reportOf = (projectId: string) =>
  `/fit/reviews?${new URLSearchParams({ project: projectId })}`;
