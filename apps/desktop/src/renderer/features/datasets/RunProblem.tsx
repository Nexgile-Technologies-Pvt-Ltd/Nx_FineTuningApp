import { ErrorState, Notice, type Problem } from '@nexgile/ui';
import { Link } from 'react-router';

/** Why a model did not start to work. A decision that is missing is not an error, only a step more. */
export function RunProblem({ problem }: { problem: Problem }) {
  if (problem.code !== 'registry.gate_open') return <ErrorState problem={problem} compact />;
  return (
    <Notice
      tone="info"
      title="This model needs a decision first"
      action={<Link to="/registry/gates">Open “Decisions”</Link>}
    >
      In this project, a person has to say yes before a model writes or judges training data. The
      question is on the page “Decisions”. Start again after it. Nothing was changed so far.
    </Notice>
  );
}
