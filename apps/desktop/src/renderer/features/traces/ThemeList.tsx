import { Link } from 'react-router';
import type { Theme } from './failures';
import { address } from './project';
import { cases, nameOf, PlanLabel, percent, TrendLabel } from './themeWords';

/** The themes with their size and a few questions. A theme that was split shows its parts. */
export function ThemeList(props: { themes: readonly Theme[]; total: number; projectId: string }) {
  const { themes, total, projectId } = props;
  return (
    <ul className="traces-themes">
      {themes.map((it) => (
        <li key={it.id}>
          <OneTheme theme={it} total={total} projectId={projectId} />
        </li>
      ))}
    </ul>
  );
}

function OneTheme({ theme, total, projectId }: { theme: Theme; total: number; projectId: string }) {
  const name = nameOf(theme);
  return (
    <article className="traces-theme" aria-label={name}>
      <h3 dir="auto">
        {theme.size > 0 ? <Link to={address(`/themes/${theme.id}`, projectId)}>{name}</Link> : name}
      </h3>
      <p>
        {sizeInWords(theme, total)}{' '}
        {(theme.kind !== 'other' || theme.plan !== null) && <PlanLabel plan={theme.plan} />}
      </p>
      {theme.examples.length > 0 && theme.kind !== 'error' && (
        <ul className="traces-examples" aria-label={`Examples of ${name}`}>
          {theme.examples.map((it) => (
            <li key={it.id} dir="auto">
              {it.question || 'No text'}
            </li>
          ))}
        </ul>
      )}
      <Later theme={theme} />
      {theme.parts.length > 0 && (
        <ThemeList themes={theme.parts} total={theme.size} projectId={projectId} />
      )}
    </article>
  );
}

function sizeInWords(theme: Theme, total: number): string {
  const gone = theme.size_at_first - theme.size;
  const said = [`${cases(theme.size)}, ${percent(theme.size, total)}.`];
  if (theme.kind === 'other') said.push('They fit nowhere.');
  if (gone > 0) said.push(`${cases(gone)} deleted since then.`);
  return said.join(' ');
}

/** Only the versions that are new, or the first one when none is. */
function Later({ theme }: { theme: Theme }) {
  const { follow_up: found } = theme;
  if (!found || found.later.length === 0) return null;
  const isNew = found.later.filter((it) => it.is_new);
  return (
    <ul className="traces-feedback">
      {(isNew.length > 0 ? isNew : found.later.slice(0, 1)).map((it) => (
        <li key={it.version_id ?? it.name}>
          <span dir="auto">{it.name || 'Later'}</span>: {percent(it.cases, it.out_of)}, before{' '}
          {percent(found.cases, found.out_of)} <TrendLabel trend={it.trend} />
        </li>
      ))}
    </ul>
  );
}
