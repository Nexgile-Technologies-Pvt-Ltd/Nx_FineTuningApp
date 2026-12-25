/** Try one grader before a test set uses it. */
import { unwrap } from '@nexgile/api-client';
import { Card, Load, PageHeader, useRequest } from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { GraderKind } from './data';
import { finishGrader, GraderFields, newGrader } from './GraderFields';
import { GraderTrial } from './GraderTrial';

export function useGraderKinds() {
  return useRequest((signal) => unwrap(engine.GET('/api/v1/evaluation/graders', { signal })), []);
}

export function GradersScreen() {
  const kinds = useGraderKinds();
  return (
    <>
      <PageHeader title="Try a grader" trail={<Link to="/evaluation">Test sets</Link>}>
        A grader decides whether an answer is good enough. Type right, wrong and borderline answers,
        and see what it says. Nothing is saved.
      </PageHeader>
      <Load state={kinds} loadingLabel="Loading the graders">
        {(data) => <Trial kinds={data.items} />}
      </Load>
    </>
  );
}

function Trial({ kinds }: { kinds: readonly GraderKind[] }) {
  const [grader, setGrader] = useState(() => newGrader(kinds[0]?.kind ?? 'exact'));
  const label = kinds.find((kind) => kind.kind === grader.kind)?.label ?? grader.kind;
  return (
    <div className="nx-stack">
      <Card title="Grader">
        <GraderFields kinds={kinds} value={grader} onChange={setGrader} />
      </Card>
      <GraderTrial graders={[finishGrader(grader, kinds)]} rule="all" nameOf={() => label} />
    </div>
  );
}
