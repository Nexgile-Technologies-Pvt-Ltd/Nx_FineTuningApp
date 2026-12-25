// @vitest-environment node
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';

import { busSocket, findServices, methodCall, readMessage } from './linux-bus';

describe('the messages', () => {
  it('can be read back', () => {
    const call = methodCall(7, 'NameHasOwner', 'org.freedesktop.Notifications');
    const read = readMessage(Buffer.concat([call, Buffer.from('rest')]));
    expect(read?.length).toBe(call.length);
    expect(read?.message.type).toBe(1);
    expect(read?.message.body.toString()).toContain('org.freedesktop.Notifications');
    expect(readMessage(call.subarray(0, call.length - 1))).toBeNull();
  });
});

describe('the address of the bus', () => {
  it.each([
    ['unix:path=/run/user/1000/bus', '/run/user/1000/bus'],
    ['unix:path=/tmp/a%20b,guid=1', '/tmp/a b'],
    ['tcp:host=x;unix:abstract=/tmp/dbus-1', '\0/tmp/dbus-1'],
    ['tcp:host=localhost,port=1', null],
  ])('is read from %s', (address, expected) => {
    expect(busSocket({ DBUS_SESSION_BUS_ADDRESS: address }, 1000)).toBe(expected);
  });

  it('is missing on a computer without a bus', () => {
    expect(busSocket({ XDG_RUNTIME_DIR: '/does/not/exist' }, 1000)).toBeNull();
  });
});

it('finds nothing without a bus, or with a dead one, and does not fail', async () => {
  expect(await findServices(['a.b'], null, 0)).toEqual(new Set());
  expect(await findServices(['a.b'], '/does/not/exist', 0)).toEqual(new Set());
});

const hasBus = process.platform === 'linux' && spawnSync('dbus-daemon', ['--version']).status === 0;

describe.runIf(hasBus)('with a real bus', () => {
  const socket = path.join(mkdtempSync(path.join(tmpdir(), 'nx-bus-')), 'bus');
  let daemon: ChildProcess;

  beforeAll(async () => {
    daemon = spawn(
      'dbus-daemon',
      ['--session', '--nofork', '--print-address', `--address=unix:path=${socket}`],
      {
        stdio: ['ignore', 'pipe', 'ignore'],
      },
    );
    await new Promise((resolve) => daemon.stdout?.once('data', resolve));
  });
  afterAll(() => {
    daemon.kill();
  });

  it('tells which service exists', async () => {
    // The bus itself is the one name that always has an owner.
    const names = [
      'org.freedesktop.Notifications',
      'org.freedesktop.DBus',
      'org.kde.StatusNotifierWatcher',
    ];
    const uid = process.getuid?.() ?? 0;
    expect(await findServices(names, socket, uid)).toEqual(new Set(['org.freedesktop.DBus']));
  });
});
