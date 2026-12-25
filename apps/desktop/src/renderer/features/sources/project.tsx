import { EmptyState } from '@nexgile/ui';
import type { ScreenProps } from '../../app/feature';

/**
 * The frame does not say yet which project is open, so the address can name it:
 * `/sources?project=<id>`. The frame's own answer comes first as soon as it gives one.
 */
export function projectOf(props: ScreenProps & { projectId?: string | null }): string | null {
  return props.projectId ?? props.query.get('project');
}

export function NoProject() {
  return (
    <EmptyState title="No project is open">
      Documents belong to a project. Open a project first, then come back.
    </EmptyState>
  );
}
