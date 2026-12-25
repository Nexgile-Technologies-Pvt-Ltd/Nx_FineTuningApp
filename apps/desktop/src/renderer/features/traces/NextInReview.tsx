import { useRequest } from '@nexgile/ui';
import { Link } from 'react-router';
import { loadToReview, type ToReview } from './answers';
import { address } from './project';
import type { TraceDetails } from './requests';

const MOST = 100;

/** The way to the next request that waits, so that nobody has to go back to the list. */
export function NextInReview({ trace, projectId }: { trace: TraceDetails; projectId: string }) {
  const state = useRequest(
    (signal) => loadToReview(projectId, { cursor: null, limit: MOST, signal }),
    [projectId, trace.id],
  );
  if (state.status !== 'ready') return null;
  const next = after(trace, state.data.items);
  return next ? (
    <Link to={`${address(`/items/${next.trace.id}`, projectId)}&from=review`}>
      Next in the review
    </Link>
  ) : (
    <Link to={address('/review', projectId)}>This was the last one</Link>
  );
}

/** The list has the newest request first. At its end, those that were passed over come again. */
function after(trace: TraceDetails, items: readonly ToReview[]): ToReview | undefined {
  const others = items.filter((it) => it.trace.id !== trace.id);
  const at = Date.parse(trace.at);
  return (
    others.find((it) => {
      const other = Date.parse(it.trace.at);
      return other < at || (other === at && it.trace.id < trace.id);
    }) ?? others[0]
  );
}
