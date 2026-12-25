import { Notice, plural } from '@nexgile/ui';
import type { ReactNode } from 'react';

/** Says why a list is shorter than the number of cases. A withdrawn document or person is the
 * usual reason. */
export function DeletedCases({ count, children }: { count: number; children: ReactNode }) {
  if (count === 0) return null;
  return (
    <Notice tone="info">
      The text of {plural(count, 'case', 'cases')} was deleted for good, for example because a
      document or a person was withdrawn. {children}
    </Notice>
  );
}
