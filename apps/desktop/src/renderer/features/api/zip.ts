/** Puts a few small files into one ZIP file, without making them smaller. */
export interface ZipEntry {
  name: string;
  text: string;
}

/** 1 January 1980, the first day that this format knows. The files have no date of their own. */
const DAY = 0x21;
const NAMES_ARE_UTF8 = 0x0800;

const TABLE = Uint32Array.from({ length: 256 }, (_, start) => {
  let value = start;
  for (let bit = 0; bit < 8; bit += 1) value = value & 1 ? (value >>> 1) ^ 0xedb88320 : value >>> 1;
  return value;
});

function checksum(data: Uint8Array): number {
  let value = 0xffffffff;
  for (const byte of data) value = (value >>> 8) ^ (TABLE[(value ^ byte) & 0xff] ?? 0);
  return (value ^ 0xffffffff) >>> 0;
}

/** Numbers of the format, each as [value, bytes], the smallest byte first. */
function record(...fields: [number, 2 | 4][]): Uint8Array<ArrayBuffer> {
  const bytes = new Uint8Array(fields.reduce((sum, [, size]) => sum + size, 0));
  let at = 0;
  for (const [value, size] of fields) {
    for (let i = 0; i < size; i += 1) bytes[at + i] = (value >>> (8 * i)) & 0xff;
    at += size;
  }
  return bytes;
}

/** See "Overall .ZIP file format": https://pkware.cachefly.net/webdocs/casestudies/APPNOTE.TXT */
export function zipOf(entries: readonly ZipEntry[]): Blob {
  const encoder = new TextEncoder();
  const files: Uint8Array<ArrayBuffer>[] = [];
  const list: Uint8Array<ArrayBuffer>[] = [];
  const sizeOf = (parts: Uint8Array[]) => parts.reduce((sum, part) => sum + part.length, 0);
  for (const entry of entries) {
    const name = encoder.encode(entry.name);
    const data = encoder.encode(entry.text);
    const about: [number, 2 | 4][] = [
      [20, 2],
      [NAMES_ARE_UTF8, 2],
      [0, 2],
      [0, 2],
      [DAY, 2],
      [checksum(data), 4],
      [data.length, 4],
      [data.length, 4],
      [name.length, 2],
      [0, 2],
    ];
    const start = sizeOf(files);
    files.push(record([0x04034b50, 4], ...about), name, data);
    const place: [number, 2 | 4][] = [
      [0, 2],
      [0, 2],
      [0, 2],
      [0, 4],
      [start, 4],
    ];
    list.push(record([0x02014b50, 4], [20, 2], ...about, ...place), name);
  }
  const end = record(
    [0x06054b50, 4],
    [0, 2],
    [0, 2],
    [entries.length, 2],
    [entries.length, 2],
    [sizeOf(list), 4],
    [sizeOf(files), 4],
    [0, 2],
  );
  return new Blob([...files, ...list, end], { type: 'application/zip' });
}
