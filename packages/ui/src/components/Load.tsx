import type { ReactNode } from 'react';

import { formatDateTime } from '../lib/format';
import type { Loadable } from '../lib/useRequest';
import { Button } from './Button';
import { EmptyState, ErrorState, LoadingState, Notice } from './states';

export interface LoadProps<T> {
  state: Loadable<T>;
  /** "Loading model lines" */
  loadingLabel: string;
  children: (data: T) => ReactNode;
  /** Lists only: when is there nothing to show? */
  isEmpty?: (data: T) => boolean;
  /** An `EmptyState` that names the first step. */
  whenEmpty?: ReactNode;
}

/** Draws the right state of a `useRequest`: loading, stopped, failed, empty or ready. */
export function Load<T>({ state, loadingLabel, children, isEmpty, whenEmpty }: LoadProps<T>) {
  switch (state.status) {
    case 'loading':
      return <LoadingState label={loadingLabel} since={state.since} onCancel={state.cancel} />;
    case 'stopped':
      return (
        <EmptyState
          title="You stopped waiting"
          action={
            <Button icon="refresh" onClick={state.reload}>
              Load again
            </Button>
          }
        >
          Nothing was changed.
        </EmptyState>
      );
    case 'error':
      return <ErrorState problem={state.problem} onRetry={state.reload} />;
    case 'ready': {
      const empty = isEmpty?.(state.data) ?? false;
      return (
        <div className="nx-load" aria-busy={state.refreshing || undefined}>
          {state.problem && (
            <Notice
              tone="warn"
              title={`Could not refresh. You see the data of ${formatDateTime(state.at)}.`}
              action={
                <Button size="small" icon="refresh" onClick={state.reload}>
                  Try again
                </Button>
              }
            >
              {state.problem.detail} {state.problem.next_step}
            </Notice>
          )}
          {empty ? (whenEmpty ?? <EmptyState title="Nothing here yet" />) : children(state.data)}
        </div>
      );
    }
  }
}
