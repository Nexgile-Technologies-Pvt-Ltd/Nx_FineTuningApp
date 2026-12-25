import { useEffect, useState, type ReactNode } from 'react';

import { cx } from '../lib/cx';
import type { Problem } from '../lib/problem';
import { Button } from './Button';
import { Icon, type IconName } from './Icon';
import type { Tone } from './StatusLabel';

export interface EmptyStateProps {
  /** What is not there: "No model lines yet". */
  title: string;
  /** Why, and what the first step is. */
  children?: ReactNode;
  /** The button for the first step. */
  action?: ReactNode;
}

export function EmptyState({ title, children, action }: EmptyStateProps) {
  return (
    <div className="nx-state">
      <Icon name="stateNone" className="nx-state-icon" />
      <h3>{title}</h3>
      {children && <div className="nx-state-text">{children}</div>}
      {action && <div className="nx-state-action">{action}</div>}
    </div>
  );
}

/** Seconds since a time, counted once a second while the component is shown. */
function useSecondsSince(start: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return Math.max(0, Math.floor((now - start) / 1000));
}

/** After this many seconds the user is told that it takes long (proposed). */
export const SLOW_AFTER_SECONDS = 5;

export interface LoadingStateProps {
  /** What is being loaded: "Loading model lines". */
  label: string;
  /** When it started, from `Date.now()`. */
  since?: number;
  onCancel?: () => void;
}

export function LoadingState({ label, since, onCancel }: LoadingStateProps) {
  const [mounted] = useState(() => Date.now());
  const seconds = useSecondsSince(since ?? mounted);
  const slow = seconds >= SLOW_AFTER_SECONDS;
  return (
    <div className="nx-state nx-state-loading" role="status">
      <span className="nx-spinner nx-spinner-l" aria-hidden="true" />
      <h3>{label}</h3>
      {slow && (
        <div className="nx-state-text">
          <p>This is taking longer than usual. It is still working.</p>
          <p aria-hidden="true">{seconds} seconds so far</p>
        </div>
      )}
      {slow && onCancel && (
        <div className="nx-state-action">
          <Button onClick={onCancel}>Stop waiting</Button>
        </div>
      )}
    </div>
  );
}

export interface ErrorStateProps {
  problem: Problem;
  onRetry?: (() => void) | undefined;
  /** Inside a form or a dialog. */
  compact?: boolean;
}

export function ErrorState({ problem, onRetry, compact }: ErrorStateProps) {
  return (
    <div className={cx('nx-state', 'nx-state-error', compact && 'nx-state-compact')} role="alert">
      <Icon name="stateBad" className="nx-state-icon" />
      <h3>{problem.detail}</h3>
      <div className="nx-state-text">
        <p>{problem.next_step}</p>
        <p className="nx-code-line">
          Code for support: <code>{problem.code}</code>
        </p>
      </div>
      {onRetry && (
        <div className="nx-state-action">
          <Button icon="refresh" onClick={onRetry}>
            Try again
          </Button>
        </div>
      )}
    </div>
  );
}

const NOTICE_ICON: Record<Tone, IconName> = {
  good: 'stateGood',
  warn: 'stateWarn',
  bad: 'stateBad',
  info: 'stateInfo',
  quiet: 'stateInfo',
};

const NOTICE_WORD: Record<Tone, string> = {
  good: 'Done',
  warn: 'Warning',
  bad: 'Problem',
  info: 'Note',
  quiet: 'Note',
};

export interface NoticeProps {
  tone: Tone;
  title?: string;
  children?: ReactNode;
  action?: ReactNode;
}

/** One message about the whole screen, above its content. */
export function Notice({ tone, title, children, action }: NoticeProps) {
  return (
    <div className={cx('nx-notice', `nx-tone-${tone}`)}>
      <Icon name={NOTICE_ICON[tone]} />
      <div className="nx-notice-text">
        <span className="nx-sr">{NOTICE_WORD[tone]}: </span>
        {title && <strong>{title}</strong>}
        {children && <div>{children}</div>}
      </div>
      {action && <div className="nx-notice-action">{action}</div>}
    </div>
  );
}

/** Shown wherever a value does not come from the user's own data. */
export function SampleDataNotice(props: { children?: ReactNode }) {
  return (
    <Notice tone="warn" title="Sample data">
      {props.children ?? 'These names and numbers are made up. They are not results.'}
    </Notice>
  );
}

export interface RefusalProps {
  /** What the app will not do: "This model cannot be the teacher." */
  title: string;
  /** The rule, in words, with its name: "The licence gate refuses teachers whose terms…" */
  rule: ReactNode;
  /** The number or fact behind it: "93 of 100 cases passed. The gate asks for 95." */
  because: ReactNode;
  /** What the user can do now. */
  nextStep: ReactNode;
  action?: ReactNode;
}

/** Every refusal names the rule, the number and the next step. */
export function Refusal({ title, rule, because, nextStep, action }: RefusalProps) {
  return (
    <div className="nx-refusal" role="group" aria-label={title}>
      <h3>
        <Icon name="stateOff" />
        <span>{title}</span>
      </h3>
      <dl>
        <dt>Rule</dt>
        <dd>{rule}</dd>
        <dt>Why</dt>
        <dd>{because}</dd>
        <dt>Next step</dt>
        <dd>{nextStep}</dd>
      </dl>
      {action && <div className="nx-refusal-action">{action}</div>}
    </div>
  );
}
