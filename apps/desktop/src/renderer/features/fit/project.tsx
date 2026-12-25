import { EmptyState } from '@nexgile/ui';
import type { ScreenProps } from '../../app/feature';

/**
 * The open project. The frame says which one it is. As long as it has no list of
 * projects, the address can name one: `/fit/usage?project=<id>`.
 */
export function projectOf(props: ScreenProps): string | null {
  return props.projectId ?? props.query.get('project');
}

/** An address inside this feature that keeps the project of the current one. */
export function linkTo(props: ScreenProps, path: string): string {
  const project = props.projectId ? null : props.query.get('project');
  return project ? `${path}?project=${encodeURIComponent(project)}` : path;
}

export function NoProject({ what }: { what: string }) {
  return (
    <EmptyState title="No project is open">
      {what} belongs to a project. Open a project first, then come back.
    </EmptyState>
  );
}
