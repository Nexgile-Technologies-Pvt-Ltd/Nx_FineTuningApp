/** Try one grader before a test set uses it. */
import { unwrap } from '@nexgile/api-client';
import { Card, Load, PageHeader, useRequest } from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import type { GraderKind } from './data';
import { finishGrader, GraderFields, newGrader } from './GraderFields';
import { GraderTrial } from './GraderTrial';

/** With a model line also the graders that its project has added. */
export function useGraderKinds(lineId: string | null) {
  return useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/graders', {
          params: { query: lineId ? { line_id: lineId } : {} },
          signal,
        }),
      ),
    [lineId],
  );
}

export function GradersScreen({ query }: ScreenProps) {
  const line = query.get('line');
  const kinds = useGraderKinds(line);
  return (
    <>
      <PageHeader
        title="Try a grader"
        trail={<Link to={line ? `/evaluation?line=${line}` : '/evaluation'}>Test sets</Link>}
      >
        A grader decides whether an answer is good enough. Type right, wrong and borderline answers,
        and see what it says. Nothing is saved.
        {line && (
          <>
            {' '}
            <Link to={`/evaluation/lines/${line}/graders`}>Your own graders</Link>
          </>
        )}
      </PageHeader>
      <Load state={kinds} loadingLabel="Loading the graders">
        {(data) => <Trial kinds={data.items} wanted={query.get('kind')} lineId={line} />}
      </Load>
    </>
  );
}

interface TrialProps {
  kinds: readonly GraderKind[];
  wanted: string | null;
  lineId: string | null;
}

function Trial({ kinds, wanted, lineId }: TrialProps) {
  const [grader, setGrader] = useState(() => {
    const first = kinds.find((kind) => kind.kind === wanted) ?? kinds[0];
    return newGrader(first?.kind ?? 'exact');
  });
  const label = kinds.find((kind) => kind.kind === grader.kind)?.label ?? grader.kind;
  return (
    <div className="nx-stack">
      <Card title="Grader">
        <GraderFields kinds={kinds} value={grader} onChange={setGrader} />
      </Card>
      <GraderTrial
        graders={[finishGrader(grader, kinds)]}
        rule="all"
        lineId={lineId}
        nameOf={() => label}
      />
    </div>
  );
}
