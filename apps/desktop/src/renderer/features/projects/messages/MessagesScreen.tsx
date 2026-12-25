/** Messages about approvals, failures, drift and budgets, by email, Slack, Teams and webhook (WS-7). */
import { unwrap } from '@nexgile/api-client';
import { Card, EmptyState, Load, Notice, PageHeader, useRequest } from '@nexgile/ui';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { useLiveReload } from '../../../app/live';
import { usePeopleSignIn, useRights } from '../../../app/rights';
import { Channels } from './Channels';
import { Rules } from './Rules';
import { SentMessages } from './SentMessages';
import { isBroken, MESSAGES_PATH } from './words';
import '../projects.css';

function useChannels(isAsked: boolean) {
  const channels = useRequest(
    async (signal) =>
      isAsked ? unwrap(engine.GET('/api/v1/projects/messages/channels', { signal })) : [],
    [isAsked],
  );
  useLiveReload(isAsked ? ['projects.messages_changed'] : [], channels.reload);
  return channels;
}

export function MessagesScreen() {
  const mayManage = useRights()('manage', null);
  const onServer = usePeopleSignIn();
  const channels = useChannels(mayManage);
  // The two lists begin again when something was sent or changed.
  const round = channels.status === 'ready' ? channels.at : 0;
  return (
    <div className="nx-stack">
      <PageHeader title="Messages">
        The app can tell people outside of it that something waits for them. A message names the
        project, the model line and what happened, with a link. It never holds the text of a
        document, a question or an answer.{' '}
        {!onServer && 'The app sends messages while it is open, and catches up after a start.'}
      </PageHeader>
      {mayManage ? (
        <Load state={channels} loadingLabel="Loading the channels">
          {(found) => (
            <>
              <Channels channels={found} onChanged={channels.reload} />
              {found.length > 0 && (
                <>
                  <Rules channels={found} round={round} onChanged={channels.reload} />
                  <SentMessages round={round} onChanged={channels.reload} />
                </>
              )}
            </>
          )}
        </Load>
      ) : (
        <EmptyState title="An admin sets up the messages">
          Only somebody who manages the whole team server can see and change where messages go.
        </EmptyState>
      )}
    </div>
  );
}

/** In the settings: whether each channel works. */
export function MessagesCard() {
  const mayManage = useRights()('manage', null);
  const channels = useChannels(mayManage);
  if (!mayManage) return null;
  return (
    <Card title="Messages by email, Slack, Teams and webhook">
      <div className="nx-stack">
        <Load state={channels} loadingLabel="Loading the channels">
          {(found) => {
            const broken = found.filter(isBroken);
            if (found.length === 0) return <p>No channel is set up. The app sends nothing.</p>;
            if (broken.length === 0) return <p>No channel has a problem now.</p>;
            return broken.map((one) => (
              <Notice key={one.id} tone="bad" title={`“${one.name}” does not work now.`}>
                {one.error} {one.next_step}
              </Notice>
            ));
          }}
        </Load>
        <Link to={MESSAGES_PATH}>Open the messages</Link>
      </div>
    </Card>
  );
}
