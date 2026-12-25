import { EmptyState } from '@nexgile/ui';
import type { ScreenProps } from '../../app/feature';

/** The project that is open. */
export function projectOf(props: ScreenProps): string | null {
  return props.projectId ?? null;
}

export function NoProject() {
  return (
    <EmptyState title="No project is open">
      Documents belong to a project. Open a project first, then come back.
    </EmptyState>
  );
}
