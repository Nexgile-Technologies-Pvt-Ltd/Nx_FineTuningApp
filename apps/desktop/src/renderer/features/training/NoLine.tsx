import { EmptyState } from '@nexgile/ui';

export function NoLine() {
  return (
    <EmptyState title="No model line is open">
      Training belongs to a model line. Open a project and one of its model lines first, then come
      back.
    </EmptyState>
  );
}
