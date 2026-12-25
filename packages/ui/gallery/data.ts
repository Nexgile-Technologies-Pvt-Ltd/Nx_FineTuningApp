/** Everything here is made up. It only shows what the components look like. */

export interface SampleRow {
  id: string;
  question: string;
  category: string;
  tokens: number;
  state: 'approved' | 'waiting' | 'rejected';
  added: string;
}

const CATEGORIES = ['Claims', 'Fraud flags', 'Refusals', 'Letters', 'Policy terms'];
const STATES = ['approved', 'approved', 'waiting', 'rejected'] as const;
const START = Date.UTC(2026, 10, 1, 8, 0, 0);

export function sampleRow(index: number): SampleRow {
  // A fixed rule in place of a random number, so that pictures can be compared.
  const mixed = (index * 7919 + 104729) % 9973;
  return {
    id: `sample-${index}`,
    question: `Sample question ${index + 1}: is water damage covered by policy ${1000 + (mixed % 900)}?`,
    category: CATEGORIES[mixed % CATEGORIES.length] as string,
    tokens: 40 + (mixed % 2400),
    state: STATES[mixed % STATES.length] as SampleRow['state'],
    added: new Date(START + index * 61_000).toISOString(),
  };
}

export function sampleRows(count: number): SampleRow[] {
  return Array.from({ length: count }, (_, index) => sampleRow(index));
}

export function wait(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener('abort', () => {
      clearTimeout(timer);
      reject(signal.reason);
    });
  });
}
