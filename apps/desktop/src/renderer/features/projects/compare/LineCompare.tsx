/** The view "Compare" of a model line. The choices are in the address, so other screens can link. */
import { useSearchParams } from 'react-router';
import type { Line } from '../words';
import { LayersView } from './LayersView';
import { PrecisionsView } from './PrecisionsView';
import { TeacherView } from './TeacherView';

export function LineCompare({ line }: { line: Line }) {
  const [query, setQuery] = useSearchParams();
  const choose = (values: Record<string, string | null>) =>
    setQuery(
      (old) => {
        const next = new URLSearchParams(old);
        for (const [name, value] of Object.entries(values)) {
          if (value === null) next.delete(name);
          else next.set(name, value);
        }
        return next;
      },
      { replace: true },
    );
  return (
    <div className="nx-stack">
      <PrecisionsView
        line={line}
        versionId={query.get('build')}
        onVersion={(build) => choose({ build })}
      />
      <TeacherView line={line} runId={query.get('distil')} onRun={(distil) => choose({ distil })} />
      <LayersView
        line={line}
        versionId={query.get('layers')}
        againstId={query.get('against')}
        onChoose={(layers, against) => choose({ layers, against })}
      />
    </div>
  );
}
