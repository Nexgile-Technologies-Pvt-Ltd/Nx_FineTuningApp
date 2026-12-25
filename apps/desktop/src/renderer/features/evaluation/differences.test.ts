import { expect, it } from 'vitest';
import { type Case, checkFacts } from './data';
import { markDifferences, MOST_PIECES } from './differences';
import { findPassage } from './SourcePassage';

/** The text with [ ] around each mark. */
const marked = (text: string, other: string) =>
  markDifferences(text, other)
    ?.map((part) => (part.different ? `[${part.text}]` : part.text))
    .join('');

it.each([
  ['The limit is 1,000 EUR.', 'The limit is 2,000 EUR.', 'The limit is [1],000 EUR.'],
  ['Yes, within 30 days.', 'No, within 14 days.', '[Yes], within [30] days.'],
  ['same text', 'same text', 'same text'],
  ['one two three', '', '[one two three]'],
  ['a new phrase here', 'a here', 'a [new phrase] here'],
  ['Größe über 5 m', 'Größe über 6 m', 'Größe über [5] m'],
  ['line\nbreak', 'line break', 'line\nbreak'],
])('marks %j against %j', (text, other, expected) => {
  expect(marked(text, other)).toBe(expected);
});

it('never changes the text itself', () => {
  const text = '  <b>Two</b>\n\n| a | b |  ';
  const parts = markDifferences(text, 'Two a b') ?? [];
  expect(parts.map((part) => part.text).join('')).toBe(text);
});

it('leaves very long answers without marks, and stays quick below that', () => {
  const long = 'word '.repeat(MOST_PIECES);
  expect(markDifferences(long, 'word')).toBeNull();
  const start = performance.now();
  const half = Array.from({ length: MOST_PIECES / 2 - 1 }, (_, n) => `w${n % 7}`).join(' ');
  expect(markDifferences(half, half.replaceAll('w3', 'x'))).not.toBeNull();
  expect(performance.now() - start).toBeLessThan(2_000);
});

it('finds a passage although lines break elsewhere, and treats signs as plain text', () => {
  expect(findPassage('A (b)\n c? d', '(b) c?')).toEqual({ start: 2, end: 9 });
  expect(findPassage('Something else', 'not there')).toBeNull();
  expect(findPassage('Text', '  ')).toBeNull();
});

it('says when a model suggested a case', () => {
  const item = {
    origin: 'model',
    source_name: 'Sample model',
    text: { question: 'Sample?' },
  } as unknown as Case;
  expect(checkFacts(item)).toEqual([
    { label: 'Suggested by a model', value: 'Sample model, and a person took it over' },
  ]);
});
