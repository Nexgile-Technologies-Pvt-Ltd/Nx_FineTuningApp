import { Card, ErrorState, formatNumber, plural, useRequest } from '@nexgile/ui';
import { useEffect } from 'react';
import { loadOverview, type Overview, type Side, type SideCounts } from './requests';
import { SIDES } from './words';

const ORDER: readonly Side[] = ['free', 'training', 'testing', 'kept_out'];
const sum = (counts: SideCounts) => ORDER.reduce((all, side) => all + counts[side], 0);

/** How many conversations are free, for training and for testing. `round` grows after a change. */
export function CasesCard({ projectId, round }: { projectId: string; round: number }) {
  const state = useRequest((signal) => loadOverview(projectId, signal), [projectId]);
  const { reload } = state;
  useEffect(() => {
    if (round > 0) reload();
  }, [round, reload]);
  if (state.status === 'error') {
    return <ErrorState problem={state.problem} onRetry={state.reload} compact />;
  }
  if (state.status !== 'ready') return null;
  const all = state.data;
  if (sum(all.here) + sum(all.gone) === 0) return null;
  return (
    <Card title={plural(sum(all.here), 'conversation', 'conversations')}>
      <p className="nx-hint">
        Each conversation is used once: for training or for testing. All its requests and its near
        copies go with it, so that a test never asks what the model has learned.
      </p>
      <Numbers all={all} />
      {all.here.kept_out > 0 && (
        <p className="nx-hint">
          {plural(all.here.kept_out, 'conversation is', 'conversations are')} kept out, because one
          resembles both a conversation for training and one for testing.
        </p>
      )}
      {all.not_compared > 0 && (
        <p className="nx-hint">
          The app is still comparing {plural(all.not_compared, 'new one', 'new ones')} with the
          others.
        </p>
      )}
    </Card>
  );
}

function Numbers({ all }: { all: Overview }) {
  const agents = all.agents.length > 1 ? all.agents : [];
  const shown = ORDER.filter((side) => side !== 'kept_out' || all.here[side] + all.gone[side] > 0);
  const row = (name: string, counts: SideCounts) => (
    <tr key={name}>
      <th scope="row">{name}</th>
      {shown.map((side) => (
        <td key={side}>{formatNumber(counts[side])}</td>
      ))}
    </tr>
  );
  return (
    <div className="traces-scroll">
      <table className="traces-numbers">
        <thead>
          <tr>
            <td />
            {shown.map((side) => (
              <th key={side} scope="col">
                {SIDES[side]}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {agents.map((it) => row(it.agent_name, it.counts))}
          {row(agents.length > 0 ? 'All agents' : 'Stored', all.here)}
          {sum(all.used) > 0 && row('In a dataset or a test set', all.used)}
          {sum(all.gone) > 0 && row('Deleted, still counted as used', all.gone)}
        </tbody>
      </table>
    </div>
  );
}
