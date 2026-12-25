/** The guide in `docs/api/` and its examples. They are part of the app, so they can be read offline. */
const PLACE = '../../../../../../docs/api/';

const guides = import.meta.glob<string>('../../../../../../docs/api/*.md', {
  query: '?raw',
  import: 'default',
  eager: true,
});
const examples = import.meta.glob<string>(
  '../../../../../../docs/api/examples/**/*.{py,jsonl,txt}',
  {
    query: '?raw',
    import: 'default',
  },
);

export const GUIDE = 'README.md';

export function guideText(name: string): string | null {
  return guides[PLACE + name] ?? null;
}

/** The names of all pages of the guide. */
export const PAGES = Object.keys(guides).map((path) => path.slice(PLACE.length));

/** The paths of the examples, as the guide names them: "examples/upload.py". */
export const EXAMPLES = Object.keys(examples).map((path) => path.slice(PLACE.length));

export async function exampleText(path: string): Promise<string | null> {
  return (await examples[PLACE + path]?.()) ?? null;
}
