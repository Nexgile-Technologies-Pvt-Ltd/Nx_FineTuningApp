import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

import { checkFiles } from '../components/FileDrop';
import { parseNumber } from '../components/fields';
import { diffLines } from './diff';
import {
  formatBytes,
  formatCompact,
  formatDate,
  formatDateTime,
  formatDuration,
  formatMoney,
  formatNumber,
  formatShare,
} from './format';
import { toProblem } from './problem';

describe('formatting', () => {
  it('never shows a missing value as zero', () => {
    for (const format of [formatNumber, formatCompact, formatShare, formatBytes]) {
      expect(format(null, undefined as never)).toBe('no data');
      expect(format(Number.NaN, undefined as never)).toBe('no data');
    }
    expect(formatMoney(null, 'USD')).toBe('no data');
    expect(formatDateTime(null)).toBe('no data');
    expect(formatDuration(undefined)).toBe('no data');
  });

  it('shows a day as that day, in every time zone', () => {
    expect(formatDate('2026-12-25', 'en-US')).toBe('Dec 25, 2026');
    expect(formatDate(null)).toBe('no data');
    expect(formatDate('2026-12-25T09:00:00Z')).toBe('no data');
  });

  it('shows money from whole micro-units, and small prices in full', () => {
    expect(formatMoney(22_000_000_000, 'USD', 'en-US')).toBe('$22,000.00');
    expect(formatMoney(150, 'USD', 'en-US')).toBe('$0.00015');
    expect(formatMoney(0, 'EUR', 'en-US')).toBe('€0.00');
    expect(formatMoney(-5_250_000, 'USD', 'en-US')).toBe('-$5.25');
  });

  it('shortens only large numbers', () => {
    expect(formatCompact(1284, 'en-US')).toBe('1,284');
    expect(formatCompact(12_900, 'en-US')).toBe('12.9K');
    expect(formatCompact(2_400_000_000, 'en-US')).toBe('2.4B');
  });

  it('shows shares, sizes, times and durations', () => {
    expect(formatShare(0.849, 'en-US')).toBe('84.9%');
    expect(formatBytes(1_500_000, 'en-US')).toBe('1.5 MB');
    expect(formatDuration(95)).toBe('1 min 35 s');
    expect(formatDuration(7200)).toBe('2 h');
    expect(
      formatDateTime('2026-12-25T23:30:00Z', { locale: 'en-GB', timeZone: 'Asia/Kolkata' }),
    ).toBe('26 Dec 2026, 05:00');
  });
});

describe('parseNumber', () => {
  it.each([
    ['2048', 2048],
    [' 1,234.5 ', 1234.5],
    ['1 234', 1234],
    ['-0.5', -0.5],
    ['.5', 0.5],
  ])('reads %s', (text, value) => expect(parseNumber(text)).toBe(value));

  it.each(['', '-', '1e5', '1,23', '12 tokens', '.', 'NaN'])('refuses "%s"', (text) =>
    expect(parseNumber(text)).toBeNull(),
  );
});

describe('diffLines', () => {
  const signs = (before: string, after: string) =>
    diffLines(before, after)
      .map((line) => `${{ same: ' ', added: '+', removed: '-' }[line.kind]}${line.text}`)
      .join('\n');

  it('finds the shortest change', () => {
    expect(signs('a\nb\nc\nd\n', 'a\nx\nc\nd\ne\n')).toBe(' a\n-b\n+x\n c\n d\n+e');
    expect(signs('a\nb\nc\na\nb\nb\na', 'c\nb\na\nb\na\nc').match(/^[+-]/gm)).toHaveLength(5);
  });

  it('copes with empty and equal texts, and with other line ends', () => {
    expect(signs('', '')).toBe('');
    expect(signs('', 'a')).toBe('+a');
    expect(signs('a', '')).toBe('-a');
    expect(signs('a\r\nb\r\n', 'a\nb\n')).toBe(' a\n b');
  });

  it('gives both texts back, for many pairs of texts', () => {
    let seed = 7;
    const next = (n: number) => {
      seed = (seed * 48271) % 2147483647;
      return seed % n;
    };
    const text = () => Array.from({ length: next(30) }, () => 'abc'[next(3)]).join('\n');
    for (let round = 0; round < 300; round += 1) {
      const before = text();
      const after = text();
      const lines = diffLines(before, after);
      const side = (kind: 'added' | 'removed') =>
        lines.filter((line) => line.kind !== kind).map((line) => line.text);
      expect(side('added').join('\n')).toBe(before);
      expect(side('removed').join('\n')).toBe(after);
      expect(side('added').length).toBe(lines.filter((line) => line.before !== null).length);
    }
  });

  it('stays quick when everything changed', () => {
    const many = (word: string) =>
      Array.from({ length: 20_000 }, (_, i) => `${word} ${i}`).join('\n');
    const lines = diffLines(many('old'), many('new'));
    expect(lines).toHaveLength(40_000);
  }, 20_000);
});

describe('checkFiles', () => {
  const file = (name: string, size = 10) => new File(['x'.repeat(size)], name);

  it('says why a file is refused', () => {
    const { taken, refused } = checkFiles([file('A.PDF'), file('b.exe'), file('big.pdf', 2000)], {
      accept: ['.pdf'],
      maxBytes: 1000,
    });
    expect(taken.map((f) => f.name)).toEqual(['A.PDF']);
    expect(refused).toEqual([
      { name: 'b.exe', reason: 'Only .pdf can be added.' },
      { name: 'big.pdf', reason: 'It has 2 KB. The limit is 1 KB.' },
    ]);
  });

  it('takes one file when only one is allowed', () => {
    const { taken, refused } = checkFiles([file('a'), file('b')], { multiple: false });
    expect(taken).toHaveLength(1);
    expect(refused[0]?.reason).toBe('Only one file can be added here.');
  });
});

describe('toProblem', () => {
  const problem = { code: 'x.y', detail: 'It broke.', next_step: 'Fix it.' };

  it('keeps what the engine said', () => {
    expect(toProblem(problem)).toBe(problem);
    expect(toProblem(Object.assign(new Error('HTTP 409'), { problem }))).toBe(problem);
  });

  it('always has a sentence and a next step', () => {
    for (const thrown of [new Error('boom'), 'text', null, undefined, 42]) {
      const result = toProblem(thrown);
      expect(result.detail).not.toBe('');
      expect(result.next_step).not.toBe('');
    }
  });
});

describe('the dark theme', () => {
  it('has the same values for the system setting and for the switch', () => {
    const css = readFileSync(join(import.meta.dirname, '../styles/tokens.css'), 'utf8');
    const block = (start: string) => {
      const from = css.indexOf(start);
      return css
        .slice(css.indexOf('{', from) + 1, css.indexOf('}', from))
        .split('\n')
        .map((line) => line.trim())
        .filter(Boolean);
    };
    expect(block(":root:not([data-theme='light'])")).toEqual(block(":root[data-theme='dark']"));
  });
});
