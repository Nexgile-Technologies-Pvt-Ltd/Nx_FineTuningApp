/** Days without a time. The engine counts them in UTC. */

const DAY_MS = 86_400_000;

/** The day a number of days from now, such as "2026-12-25". */
export const dayIn = (days: number): string =>
  new Date(Date.now() + days * DAY_MS).toISOString().slice(0, 10);
