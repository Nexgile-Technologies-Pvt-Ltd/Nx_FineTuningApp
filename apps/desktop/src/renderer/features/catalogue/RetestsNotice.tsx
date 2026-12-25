/** On the list of models: the schedule found new base models, and asks before it tests them. */
import { unwrap } from '@nexgile/api-client';
import { Button, Notice, useRequest } from '@nexgile/ui';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { RETEST_TOPIC } from './retestWords';

export function RetestsNotice() {
  const navigate = useNavigate();
  const lines = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/catalogue/retests/lines', { signal })),
    [],
  );
  useLiveReload([RETEST_TOPIC], () => 'reload' in lines && lines.reload());
  if (lines.status !== 'ready') return null;
  const asking = lines.data.items.filter((row) => row.newest?.state === 'asks');
  const [first] = asking;
  if (!first) return null;
  const one = asking.length === 1;
  return (
    <Notice
      tone="info"
      title={
        one
          ? `There are new base models for “${first.line_name}”. The app asks before it tests them.`
          : `There are new base models for ${asking.length} model lines. The app asks before it tests them.`
      }
      action={
        <Button
          size="small"
          onClick={() => navigate(`/catalogue/retests${one ? `/${first.line_id}` : ''}`)}
        >
          Show the new models
        </Button>
      }
    />
  );
}
