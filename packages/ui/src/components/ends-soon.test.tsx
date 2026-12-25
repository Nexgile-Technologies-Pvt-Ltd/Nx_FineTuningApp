import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { EndsSoon, timeLeft } from './EndsSoon';

const MINUTE = 60_000;
const START = Date.parse('2026-12-25T09:00:00Z');
const at = (minutes: number) => new Date(START + minutes * MINUTE).toISOString();
const spoken = () => document.querySelector('[data-nx-announce="assertive"]')?.textContent ?? '';

beforeEach(() => {
  vi.useFakeTimers({ now: START });
  document.querySelector('[data-nx-announce="assertive"]')?.remove();
});
afterEach(() => {
  vi.useRealTimers();
});

/** What is on the screen, without the hidden words for a screen reader. */
const shown = () => document.querySelector('.nx-notice strong')?.textContent ?? null;
const wait = (minutes: number) => act(() => vi.advanceTimersByTime(minutes * MINUTE + 100));

it('warns in time, once, and says when it is over', () => {
  render(
    <EndsSoon
      what="Your session"
      at={at(60)}
      warnMinutes={10}
      action={<button type="button">Stay</button>}
    />,
  );
  wait(49);
  expect(screen.queryByRole('button')).toBeNull();
  expect(spoken()).toBe('');
  wait(1);
  expect(shown()).toBe('Your session ends in 9 minutes.');
  expect(screen.getByRole('button', { name: 'Stay' })).toBeTruthy();
  const first = spoken();
  expect(first).toBe('Your session ends in 9 minutes.');
  for (let passed = 0; passed < 3; passed += 1) wait(1);
  // the text goes on, and nobody has to hear it each minute
  expect(shown()).toBe('Your session ends in 6 minutes.');
  expect(spoken()).toBe(first);
  for (let passed = 0; passed < 7; passed += 1) wait(1);
  expect(shown()).toBe('Your session has ended.');
  expect(spoken()).toBe('Your session has ended.');
});

it('goes away when there is more time', () => {
  const { rerender } = render(<EndsSoon what="Your session" at={at(5)} warnMinutes={10} />);
  expect(shown()).toBe('Your session ends in 5 minutes.');
  rerender(<EndsSoon what="Your session" at={at(480)} warnMinutes={10} />);
  expect(shown()).toBeNull();
});

it('shows nothing for what never ends, and can wait for months', () => {
  const { container, rerender } = render(<EndsSoon what="The key" at={null} warnMinutes={10} />);
  expect(container.textContent).toBe('');
  const days = 24 * 60;
  rerender(<EndsSoon what="The key" at={at(90 * days)} warnMinutes={14 * days} />);
  // A browser waits 24 days at most in one go, so the clock is looked at in between.
  for (let passed = 0; passed < 75; passed += 25) wait(25 * days);
  expect(container.textContent).toBe('');
  wait(2 * days);
  wait(1);
  expect(shown()).toBe('The key ends in 12 days.');
});

it('never promises more time than there is', () => {
  expect(timeLeft(47 * 60 * MINUTE)).toBe('47 hours');
  expect(timeLeft(119 * MINUTE)).toBe('119 minutes');
  expect(timeLeft(MINUTE + 59_000)).toBe('1 minute');
  expect(timeLeft(20_000)).toBe('less than a minute');
});
