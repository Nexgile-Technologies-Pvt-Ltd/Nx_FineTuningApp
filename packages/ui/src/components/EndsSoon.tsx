/** A warning before something ends by itself, while there is still time to act (WCAG 2.2.1). */
import { type ReactNode, useEffect, useRef, useState } from 'react';

import { announce } from '../lib/announce';
import { plural } from '../lib/format';
import { Notice } from './states';

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
/** A browser cannot wait longer than this in one go. */
const LONGEST_WAIT = 2 ** 31 - 1;

/** "3 days", "2 hours", "5 minutes": the largest unit, never more than what is left. */
export function timeLeft(milliseconds: number): string {
  if (milliseconds >= 2 * DAY) return plural(Math.floor(milliseconds / DAY), 'day', 'days');
  if (milliseconds >= 2 * HOUR) return plural(Math.floor(milliseconds / HOUR), 'hour', 'hours');
  if (milliseconds >= MINUTE) {
    return plural(Math.floor(milliseconds / MINUTE), 'minute', 'minutes');
  }
  return 'less than a minute';
}

export interface EndsSoonProps {
  /** At the start of a sentence: "Your session", "The key …4f2a". */
  what: string;
  /** When it ends. Null shows nothing. */
  at: string | null;
  /** So many minutes before the end the warning comes. A person needs time to act. */
  warnMinutes: number;
  /** What happens then, and what the user can do. */
  children?: ReactNode;
  /** The button that gives more time, or a new key. */
  action?: ReactNode;
}

/**
 * Shows nothing until the end is near. A screen reader hears it twice: when the warning comes, and
 * when it has ended. The time that is left is written anew each minute, and that is not read out.
 */
export function EndsSoon({ what, at, warnMinutes, children, action }: EndsSoonProps) {
  const end = at === null ? Number.NaN : Date.parse(at);
  const [now, setNow] = useState(Date.now);
  const left = end - now;
  const near = left <= warnMinutes * MINUTE;
  const over = left <= 0;

  useEffect(() => {
    if (Number.isNaN(left) || over) return undefined;
    const wait = near ? left % MINUTE || MINUTE : left - warnMinutes * MINUTE;
    // A little later, because a timer may come a moment too early.
    const timer = setTimeout(() => setNow(Date.now()), Math.min(wait + 10, LONGEST_WAIT));
    return () => clearTimeout(timer);
  }, [left, near, over, warnMinutes]);
  // A new end, or a computer that has slept: look at the clock again.
  useEffect(() => {
    const look = () => setNow(Date.now());
    look();
    document.addEventListener('visibilitychange', look);
    return () => document.removeEventListener('visibilitychange', look);
  }, [at]);

  const words = over ? `${what} has ended.` : `${what} ends in ${timeLeft(left)}.`;
  const latest = useRef(words);
  latest.current = words;
  useEffect(() => {
    if (near) announce(latest.current, 'assertive');
  }, [near, over]);

  if (!near) return null;
  return (
    <Notice tone={over ? 'bad' : 'warn'} title={words} action={action}>
      {children}
    </Notice>
  );
}
