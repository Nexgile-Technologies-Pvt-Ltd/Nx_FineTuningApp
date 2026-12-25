import { EmptyState } from '@nexgile/ui';
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import type { ScreenProps } from '../../app/feature';

/** The project that is open. In a test, the address can name it. */
export function projectOf(props: ScreenProps): string | null {
  return props.projectId ?? props.query.get('project');
}

/** An address of this module. It names the project, so that a copied link opens the right one. */
export function pathTo(path: string, projectId: string): string {
  return `/curation${path}${path.includes('?') ? '&' : '?'}project=${encodeURIComponent(projectId)}`;
}

/** The way back to the overview, above the title of a screen. */
export function Trail(props: { projectId: string; children?: ReactNode }) {
  return (
    <>
      <Link to={pathTo('', props.projectId)}>Curation</Link>
      {props.children && <> / {props.children}</>}
    </>
  );
}

export function NoProject() {
  return (
    <EmptyState title="No project is open">
      Documents belong to a project. Open a project first, then come back.
    </EmptyState>
  );
}
