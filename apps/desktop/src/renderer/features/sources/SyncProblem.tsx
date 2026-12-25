import { ErrorState, Notice, type Problem } from '@nexgile/ui';
import { Link } from 'react-router';

/** Why a sync did not start. A decision that is missing is not an error, only a step more. */
export function SyncProblem({ problem }: { problem: Problem }) {
  if (problem.code !== 'registry.gate_open') return <ErrorState problem={problem} compact />;
  return (
    <Notice
      tone="info"
      title="This source needs a decision first."
      action={<Link to="/registry/gates">Open “Decisions”</Link>}
    >
      In this project, a person has to say yes to a new source, or to one with other rules, before
      it brings in documents. The question is on the page “Decisions”. Start the sync again after
      it.
    </Notice>
  );
}
