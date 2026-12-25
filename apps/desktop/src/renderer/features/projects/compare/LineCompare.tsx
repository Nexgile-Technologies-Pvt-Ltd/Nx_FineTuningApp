/** The view "Compare" of a model line. The choices are in the address, so other screens can link. */
import { useSearchParams } from 'react-router';
import type { Line } from '../words';
import { PrecisionsView } from './PrecisionsView';
import { TeacherView } from './TeacherView';

export function LineCompare({ line }: { line: Line }) {
  const [query, setQuery] = useSearchParams();
  const choose = (name: 'build' | 'distil') => (value: string) =>
    setQuery(
      (old) => {
        const next = new URLSearchParams(old);
        next.set(name, value);
        return next;
      },
      { replace: true },
    );
  return (
    <div className="nx-stack">
      <PrecisionsView line={line} versionId={query.get('build')} onVersion={choose('build')} />
      <TeacherView line={line} runId={query.get('distil')} onRun={choose('distil')} />
    </div>
  );
}
