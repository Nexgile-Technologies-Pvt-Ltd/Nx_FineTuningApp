import { expect, it } from 'vitest';

import { fold } from './option';
import { toSvg } from './render';
import { SAMPLE_PLOTS, SAMPLE_SOURCE } from './samples';

it.each(Object.entries(SAMPLE_PLOTS))(
  'the picture is valid SVG whatever the names are: %s',
  (_, plot) => {
    const name = `<b>"Müller" & 'Sons'</b> ]]>`;
    const svg = toSvg({
      question: name,
      headline: { finding: name, action: name, tone: 'info' },
      source: { ...SAMPLE_SOURCE, name },
      plot: { ...plot, series: plot.series.map((one) => ({ ...one, name })) },
      created: new Date('2026-12-25T09:00:00Z'),
      theme: 'light',
    });
    const picture = new DOMParser().parseFromString(svg, 'image/svg+xml');
    expect(picture.querySelector('parsererror')).toBeNull();
    expect(picture.documentElement.localName).toBe('svg');
    const texts = [...picture.querySelectorAll('text')].map((text) => text.textContent);
    expect(texts).toContain(name);
    expect(picture.querySelector('b, script, image, foreignObject')).toBeNull();
  },
);

it('writes long names on two lines, and cuts what does not fit', () => {
  expect(fold('Read documents', 150, 2)).toBe('Read documents');
  expect(fold('Lost: Copy of another document', 150, 2)).toBe('Lost: Copy of another\ndocument');
  expect(fold('Lost: The passage does not support what the answer says', 150, 2)).toBe(
    'Lost: The passage does\nnot support what the…',
  );
});
