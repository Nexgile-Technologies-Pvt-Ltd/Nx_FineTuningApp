export interface DiffLine {
  kind: 'same' | 'added' | 'removed';
  text: string;
  /** Line numbers, counted from 1. Null on the side where the line is not. */
  before: number | null;
  after: number | null;
}

/** Above this many changed lines the middle is shown as one replaced block. */
const MAX_EDITS = 2000;

/**
 * The shortest list of added and removed lines (Myers, "An O(ND) Difference
 * Algorithm and Its Variations", 1986).
 */
export function diffLines(before: string, after: string): DiffLine[] {
  const a = splitLines(before);
  const b = splitLines(after);
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start += 1;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA -= 1;
    endB -= 1;
  }

  const lines: DiffLine[] = [];
  const same = (i: number, j: number) =>
    lines.push({ kind: 'same', text: a[i] as string, before: i + 1, after: j + 1 });
  const removed = (i: number) =>
    lines.push({ kind: 'removed', text: a[i] as string, before: i + 1, after: null });
  const added = (j: number) =>
    lines.push({ kind: 'added', text: b[j] as string, before: null, after: j + 1 });

  for (let i = 0; i < start; i += 1) same(i, i);
  const steps = shortestEdit(a.slice(start, endA), b.slice(start, endB));
  if (steps) {
    for (const [i, j] of steps) {
      if (i !== null && j !== null) same(start + i, start + j);
      else if (i !== null) removed(start + i);
      else if (j !== null) added(start + j);
    }
  } else {
    for (let i = start; i < endA; i += 1) removed(i);
    for (let j = start; j < endB; j += 1) added(j);
  }
  for (let k = 0; k < a.length - endA; k += 1) same(endA + k, endB + k);
  return lines;
}

function splitLines(text: string): string[] {
  if (text === '') return [];
  const lines = text.split(/\r\n|\n|\r/);
  if (lines.at(-1) === '') lines.pop();
  return lines;
}

type Step = [number | null, number | null];

function shortestEdit(a: readonly string[], b: readonly string[]): Step[] | null {
  const n = a.length;
  const m = b.length;
  const max = Math.min(n + m, MAX_EDITS);
  const furthest = new Map<number, number>([[1, 0]]);
  const trace: Array<Map<number, number>> = [];
  for (let d = 0; d <= max; d += 1) {
    trace.push(new Map(furthest));
    for (let k = -d; k <= d; k += 2) {
      const down =
        k === -d || (k !== d && (furthest.get(k - 1) ?? -1) < (furthest.get(k + 1) ?? -1));
      let x = down ? (furthest.get(k + 1) ?? 0) : (furthest.get(k - 1) ?? 0) + 1;
      let y = x - k;
      while (x < n && y < m && a[x] === b[y]) {
        x += 1;
        y += 1;
      }
      furthest.set(k, x);
      if (x >= n && y >= m) return walkBack(trace, n, m);
    }
  }
  return null;
}

function walkBack(trace: ReadonlyArray<Map<number, number>>, n: number, m: number): Step[] {
  const steps: Step[] = [];
  let x = n;
  let y = m;
  for (let d = trace.length - 1; d >= 0; d -= 1) {
    const v = trace[d] as Map<number, number>;
    const k = x - y;
    const down = k === -d || (k !== d && (v.get(k - 1) ?? -1) < (v.get(k + 1) ?? -1));
    const previousK = down ? k + 1 : k - 1;
    const previousX = v.get(previousK) ?? 0;
    const previousY = previousX - previousK;
    while (x > previousX && y > previousY && x > 0 && y > 0) {
      x -= 1;
      y -= 1;
      steps.push([x, y]);
    }
    if (d === 0) break;
    if (down) {
      y -= 1;
      steps.push([null, y]);
    } else {
      x -= 1;
      steps.push([x, null]);
    }
  }
  return steps.reverse();
}
