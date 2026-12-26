/** The page that checks an evidence pack without the app. The engine made and signed the sample. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import page from '../../../../../../engine/nx_engine/modules/registry/check_evidence.html?raw';
import sample from '../../../../../../engine/nx_engine/modules/registry/tests/sample-evidence.zip.txt?raw';

const KEY = '2A05 A71D 7DFD FA1C BDB2 66DF 4630 9C90 BE72 2333 787E 7539 A880 C6BC 5692 86A8';
const PACK = Uint8Array.from(atob(sample.replace(/\s/g, '')), (it) => it.charCodeAt(0));

beforeEach(() => {
  const [, body = '', script = ''] = /<body>(.*)<script>(.*)<\/script>/s.exec(page) ?? [];
  document.body.innerHTML = body;
  // The page as it is. It runs here and not in jsdom, which has no WebCrypto.
  new Function(script)();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const field = (id: string) => document.getElementById(id) as HTMLInputElement;

async function check(bytes: Uint8Array, key = '', read = async () => bytes.slice().buffer) {
  const file = { name: 'pack.zip', arrayBuffer: read };
  Object.defineProperty(field('file'), 'files', { value: [file], configurable: true });
  field('key').value = key;
  const result = field('result');
  result.hidden = true;
  field('file').dispatchEvent(new Event('change'));
  await vi.waitFor(() => expect(result.hidden).toBe(false));
  return { good: result.className === 'good', text: result.textContent ?? '' };
}

const changed = (index: number) => {
  const bytes = PACK.slice();
  bytes[index] = (bytes[index] ?? 0) ^ 1;
  return bytes;
};

it('accepts the file that was signed, and shows its key', async () => {
  const { good, text } = await check(PACK);
  expect(good).toBe(true);
  expect(text).toContain('This evidence pack is exactly as signed');
  expect(text).toContain(KEY);
  expect(text).toContain('Compare this key');
});

it('compares the key that the reader expects, however it is typed', async () => {
  expect((await check(PACK, KEY.toLowerCase().replaceAll(' ', ''))).good).toBe(true);
  const other = await check(PACK, KEY.replace('2A05', '2A06'));
  expect(other.good).toBe(false);
  expect(other.text).toContain('It was signed with another key');
});

it('refuses the file when one byte changed, wherever it is', async () => {
  const end = PACK.length;
  const places = [0, 40, Math.floor(end / 2), end - 213, end - 190, end - 129, end - 128, end - 1];
  for (const place of places) {
    const { good, text } = await check(changed(place));
    expect(good, `byte ${place}`).toBe(false);
    expect(text).toContain('Do not trust it');
  }
  expect((await check(PACK.slice(0, -1))).good).toBe(false);
  expect((await check(new Uint8Array([...PACK, 0]))).good).toBe(false);
  expect((await check(new Uint8Array())).good).toBe(false);
});

it('never calls a file good when the browser cannot check it', async () => {
  vi.stubGlobal('crypto', {});
  const { good, text } = await check(PACK);
  expect(good).toBe(false);
  expect(text).toContain('This browser cannot check it');
  expect(text).toContain('Nothing was checked.');
});

it('says that nothing was checked when the browser cannot read the file', async () => {
  // Seen in Safari, when a file lies where the page may not read it.
  const { good, text } = await check(PACK, '', () =>
    Promise.reject(new DOMException('The I/O read operation failed.', 'NotReadableError')),
  );
  expect(good).toBe(false);
  expect(text).toContain('The browser could not read the file');
  expect(text).toContain('Nothing was checked.');
  expect(text).not.toContain('Do not trust it');
});
