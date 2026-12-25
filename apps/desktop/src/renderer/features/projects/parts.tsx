/** Parts that several screens of this folder show. */
import { Card, EmptyState } from '@nexgile/ui';
import { Link } from 'react-router';
import { useFirstOpenPath } from '../../app/open-paths';
import type { Line } from './words';

interface Part {
  title: string;
  words: string;
  link: string;
  /** The first one that this version of the app has. Each takes `?project=` and `?line=`.
   * `:lineId` stands for the line, as in the route of the screen. */
  paths: readonly string[];
}

const PARTS: readonly Part[] = [
  {
    title: 'Fit check',
    words: 'Whether training is the right way for this task. No run starts without an answer.',
    link: 'Open the fit check',
    paths: ['/fit'],
  },
  {
    title: 'Data',
    words: 'The versions of the dataset that this model learns from.',
    link: 'Open the datasets',
    paths: ['/datasets'],
  },
  {
    title: 'Runs',
    words: 'Every training run, with its settings and its curves.',
    link: 'Open the runs',
    paths: ['/training'],
  },
  {
    title: 'Versions',
    words: 'The trained models, and which one is live.',
    link: 'Open the versions',
    paths: ['/registry'],
  },
  {
    title: 'Tests',
    words: 'The questions with known answers that each version has to pass.',
    link: 'Open the tests',
    paths: ['/evaluation'],
  },
  {
    title: 'Policy',
    words: 'What a version must reach before it may go live.',
    link: 'Open the policy',
    paths: ['/evaluation/lines/:lineId/rules'],
  },
  {
    title: 'Endpoint',
    words: 'The address that answers with the live version.',
    link: 'Open the endpoint',
    paths: ['/serving'],
  },
];

/** On the team server, for people who see no project and may not create one. */
export function NoRole() {
  return (
    <EmptyState title="You are in no project yet">
      Your projects appear here as soon as you have a role in one. Ask an admin of the team server.
    </EmptyState>
  );
}

/** The screens that hold the data, runs, versions, tests, policy and endpoint of a line. */
export function LineParts({ line }: { line: Line }) {
  const firstOpen = useFirstOpenPath();
  const query = new URLSearchParams({ project: line.project_id, line: line.id });
  return (
    <ul className="projects-parts">
      {PARTS.map((part) => {
        const path = firstOpen(...part.paths)?.replace(':lineId', line.id);
        return (
          <li key={part.title}>
            <Card title={part.title}>
              <p>{part.words}</p>
              {path ? (
                <Link to={`${path}?${query}`}>{part.link}</Link>
              ) : (
                <p className="nx-hint">Not in this version of the app yet.</p>
              )}
            </Card>
          </li>
        );
      })}
    </ul>
  );
}
