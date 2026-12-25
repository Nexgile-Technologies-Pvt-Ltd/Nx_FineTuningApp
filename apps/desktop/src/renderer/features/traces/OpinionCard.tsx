import {
  announce,
  Button,
  Card,
  ErrorState,
  formatDateTime,
  Load,
  plural,
  type Problem,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useRights } from '../../app/rights';
import { decideOpinion, loadOpinions, type Opinions } from './answers';
import { BetterAnswers } from './BetterAnswers';
import { OpinionLabel, scoreInWords } from './opinionWords';
import type { TraceDetails } from './requests';

/** What people think of an answer, and better ones beside it. */
export function OpinionCard({ trace, projectId }: { trace: TraceDetails; projectId: string }) {
  const state = useRequest((signal) => loadOpinions(trace.id, signal), [trace.id]);
  const can = useRights();
  const mayBuild = can('build', projectId);
  return (
    <>
      <Card title="What people think of the answer">
        <Load state={state} loadingLabel="Loading what people think">
          {(found) => (
            <Said traceId={trace.id} found={found} mayBuild={mayBuild} onChanged={state.reload} />
          )}
        </Load>
      </Card>
      {state.status === 'ready' && (
        <BetterAnswers
          trace={trace}
          projectId={projectId}
          answers={state.data.better_answers}
          mayBuild={mayBuild}
          onChanged={state.reload}
        />
      )}
    </>
  );
}

function Said(props: {
  traceId: string;
  found: Opinions;
  mayBuild: boolean;
  onChanged: () => void;
}) {
  const { traceId, found, mayBuild, onChanged } = props;
  const [busy, setBusy] = useState<'good' | 'bad' | 'nobody' | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function decide(to: 'good' | 'bad' | 'nobody', isGood: boolean | null) {
    setBusy(to);
    setProblem(null);
    try {
      await decideOpinion(traceId, isGood);
      announce(isGood === null ? 'Your decision was taken back.' : 'Your decision was saved.');
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    }
    setBusy(null);
  }

  return (
    <div className="nx-stack">
      <p>
        {found.opinion && <OpinionLabel opinion={found.opinion} />} {inWords(found)}
      </p>
      {found.feedback.length > 0 && (
        <ul className="traces-feedback">
          {found.feedback.map((it) => (
            <li key={it.id}>
              <span dir="auto">{it.given_by}</span>:{' '}
              {it.score === null ? 'only a better answer' : scoreInWords(it.score)}
              <span className="nx-hint">
                {' '}
                {formatDateTime(it.at)}
                {!it.counts && '. Does not count, because this feedback looks unusual.'}
              </span>
            </li>
          ))}
        </ul>
      )}
      {problem && <ErrorState problem={problem} compact />}
      {mayBuild && (
        <div className="traces-buttons">
          <Button busy={busy === 'good'} onClick={() => void decide('good', true)}>
            It is good
          </Button>
          <Button busy={busy === 'bad'} onClick={() => void decide('bad', false)}>
            It is bad
          </Button>
          {found.decided_by && (
            <Button
              variant="quiet"
              busy={busy === 'nobody'}
              onClick={() => void decide('nobody', null)}
            >
              Take the decision back
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

function inWords(found: Opinions): string {
  if (found.decided_by && found.decided_at) {
    return `${found.decided_by} decided this on ${formatDateTime(found.decided_at)}.`;
  }
  const scores = found.feedback.filter((it) => it.counts && it.score !== null).length;
  if (scores === 0) return 'Nobody has rated this answer yet.';
  if (found.opinion === 'mixed') {
    return `${plural(scores, 'score', 'scores')}, and people do not agree. Please decide.`;
  }
  return found.opinion
    ? `From ${plural(scores, 'score', 'scores')}.`
    : `${plural(scores, 'score', 'scores')}, neither good nor bad.`;
}
