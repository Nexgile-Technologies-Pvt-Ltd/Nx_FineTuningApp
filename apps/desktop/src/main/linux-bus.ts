/**
 * Asks the Linux desktop whether it has a tray and a notification service.
 *
 * Electron cannot tell: a tray icon or a notification without a service behind it just
 * never appears. Both services are found by name on the user's D-Bus, so this file
 * speaks the few messages of D-Bus that are needed for that question.
 * Format: https://dbus.freedesktop.org/doc/dbus-specification.html
 */
import { existsSync } from 'node:fs';
import net from 'node:net';

const TIMEOUT = 1500;
const BUS = 'org.freedesktop.DBus';

export const NOTIFICATION_SERVICE = 'org.freedesktop.Notifications';
/** Electron's tray uses the StatusNotifierItem protocol. */
export const TRAY_SERVICE = 'org.kde.StatusNotifierWatcher';

/** Finds the socket of the user's bus, or null when there is none. */
export function busSocket(env: NodeJS.ProcessEnv, uid: number): string | null {
  const address = env['DBUS_SESSION_BUS_ADDRESS'];
  if (address) {
    for (const option of address.split(';')) {
      const colon = option.indexOf(':');
      if (option.slice(0, colon) !== 'unix') continue;
      const parts = new Map(
        option
          .slice(colon + 1)
          .split(',')
          .map((part) => {
            const equals = part.indexOf('=');
            return [part.slice(0, equals), decodeURIComponent(part.slice(equals + 1))] as const;
          }),
      );
      const file = parts.get('path');
      if (file) return file;
      const abstract = parts.get('abstract');
      if (abstract) return `\0${abstract}`;
    }
    return null;
  }
  const standard = `${env['XDG_RUNTIME_DIR'] ?? `/run/user/${uid}`}/bus`;
  return existsSync(standard) ? standard : null;
}

class Writer {
  private readonly bytes: number[] = [];

  align(size: number): this {
    while (this.bytes.length % size !== 0) this.bytes.push(0);
    return this;
  }

  byte(value: number): this {
    this.bytes.push(value);
    return this;
  }

  uint32(value: number): this {
    this.align(4);
    this.bytes.push(value & 0xff, (value >> 8) & 0xff, (value >> 16) & 0xff, (value >>> 24) & 0xff);
    return this;
  }

  string(value: string): this {
    const text = Buffer.from(value);
    this.uint32(text.length);
    this.bytes.push(...text, 0);
    return this;
  }

  signature(value: string): this {
    this.bytes.push(value.length, ...Buffer.from(value), 0);
    return this;
  }

  buffer(): Buffer {
    return Buffer.from(this.bytes);
  }
}

/** One call to the bus itself. `argument` is an optional text. */
export function methodCall(serial: number, member: string, argument?: string): Buffer {
  const body = argument === undefined ? Buffer.alloc(0) : new Writer().string(argument).buffer();
  const fields = new Writer();
  const field = (code: number, type: string, value: string): void => {
    fields.align(8).byte(code).signature(type);
    if (type === 'g') fields.signature(value);
    else fields.string(value);
  };
  field(1, 'o', '/org/freedesktop/DBus');
  field(2, 's', BUS);
  field(3, 's', member);
  field(6, 's', BUS);
  if (argument !== undefined) field(8, 'g', 's');
  const fieldBytes = fields.buffer();

  const head = new Writer();
  head.byte('l'.charCodeAt(0)).byte(1).byte(0).byte(1);
  head.uint32(body.length).uint32(serial).uint32(fieldBytes.length);
  const header = Buffer.concat([head.buffer(), fieldBytes]);
  const padding = Buffer.alloc((8 - (header.length % 8)) % 8);
  return Buffer.concat([header, padding, body]);
}

export interface BusMessage {
  /** 2 is an answer, 3 is an error. */
  type: number;
  replyTo: number | null;
  body: Buffer;
}

/** Reads the first message in `data`, or null when it has not fully arrived. */
export function readMessage(data: Buffer): { message: BusMessage; length: number } | null {
  if (data.length < 16) return null;
  const little = data[0] === 'l'.charCodeAt(0);
  const uint32 = (at: number): number => (little ? data.readUInt32LE(at) : data.readUInt32BE(at));
  const bodyLength = uint32(4);
  const fieldsEnd = 16 + uint32(12);
  const bodyStart = Math.ceil(fieldsEnd / 8) * 8;
  const length = bodyStart + bodyLength;
  if (data.length < length) return null;

  let replyTo: number | null = null;
  let at = 16;
  while (at < fieldsEnd) {
    at = Math.ceil(at / 8) * 8;
    const code = data[at] ?? 0;
    const type = String.fromCharCode(data[at + 2] ?? 0);
    at += 4;
    if (type === 'u') {
      if (code === 5) replyTo = uint32(at);
      at += 4;
    } else if (type === 's' || type === 'o') {
      at += 4 + uint32(at) + 1;
    } else if (type === 'g') {
      at += 1 + (data[at] ?? 0) + 1;
    } else {
      break;
    }
  }
  return {
    message: { type: data[1] ?? 0, replyTo, body: data.subarray(bodyStart, length) },
    length,
  };
}

/** Which of these names somebody answers to on the user's bus. No bus means none. */
export function findServices(
  names: readonly string[],
  socketPath: string | null,
  uid: number,
): Promise<Set<string>> {
  if (socketPath === null) return Promise.resolve(new Set());
  return new Promise((resolve) => {
    const found = new Set<string>();
    const socket = net.connect(socketPath);
    let data = Buffer.alloc(0);
    let loggedIn = false;
    let open = names.length;

    const finish = (): void => {
      clearTimeout(timer);
      socket.destroy();
      resolve(found);
    };
    const timer = setTimeout(finish, TIMEOUT);
    socket.on('error', finish);
    socket.on('close', finish);
    socket.on('connect', () => {
      const id = Buffer.from(String(uid)).toString('hex');
      socket.write(`\0AUTH EXTERNAL ${id}\r\n`);
    });
    socket.on('data', (chunk) => {
      data = Buffer.concat([data, chunk]);
      if (!loggedIn) {
        const end = data.indexOf('\r\n');
        if (end === -1) return;
        if (!data.toString('latin1', 0, end).startsWith('OK ')) return finish();
        loggedIn = true;
        data = data.subarray(end + 2);
        socket.write('BEGIN\r\n');
        socket.write(methodCall(1, 'Hello'));
        names.forEach((name, index) => socket.write(methodCall(index + 2, 'NameHasOwner', name)));
      }
      for (let next = readMessage(data); next; next = readMessage(data)) {
        data = data.subarray(next.length);
        const { type, replyTo, body } = next.message;
        const name = replyTo === null ? undefined : names[replyTo - 2];
        if (name === undefined || (type !== 2 && type !== 3)) continue;
        // A boolean is four bytes, and one of them is 1 when it is true.
        if (type === 2 && body.subarray(0, 4).includes(1)) found.add(name);
        open -= 1;
        if (open === 0) finish();
      }
    });
  });
}
