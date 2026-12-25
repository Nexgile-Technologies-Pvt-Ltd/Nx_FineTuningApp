import { EmptyState } from '@nexgile/ui';
import type { ScreenProps } from '../../app/feature';

/** An address inside this feature that stays in the project that the current address names. */
export function linkTo({ query }: ScreenProps, path: string): string {
  const project = query.get('project');
  return project ? `${path}?project=${encodeURIComponent(project)}` : path;
}

export function NoProject({ what }: { what: string }) {
  return (
    <EmptyState title="No project is open">
      {what} belongs to a project. Open a project first, then come back.
    </EmptyState>
  );
}
