/**
 * Replaces the app on macOS with Squirrel.Mac, which Electron brings along. It checks that
 * the new app carries the same signature as this one, so it needs a signed build:
 * https://www.electronjs.org/docs/latest/api/auto-updater#macos
 *
 * Squirrel only takes an address. As electron-updater does (`MacUpdater.js`, 6.8.11), the
 * app offers the checked file to it on this computer, under a name that nobody can guess.
 */
import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { stat } from 'node:fs/promises';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import { promisify } from 'node:util';

import { autoUpdater } from 'electron';

export async function installOnMac(file: string, restart: boolean): Promise<void> {
  const { size } = await stat(file);
  const secret = `/${randomUUID()}`;
  let base = '';
  const server = http.createServer((request, response) => {
    if (request.url === `${secret}/feed`) {
      response.writeHead(200, { 'content-type': 'application/json' });
      response.end(JSON.stringify({ url: `${base}${secret}/app.zip` }));
    } else if (request.url === `${secret}/app.zip`) {
      response.writeHead(200, { 'content-type': 'application/zip', 'content-length': size });
      createReadStream(file).pipe(response);
    } else {
      response.writeHead(404).end();
    }
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  try {
    autoUpdater.setFeedURL({ url: `${base}${secret}/feed` });
    await new Promise<void>((resolve, reject) => {
      autoUpdater.once('update-downloaded', () => resolve());
      autoUpdater.once('update-not-available', () => reject(new Error('Squirrel found nothing.')));
      autoUpdater.once('error', reject);
      autoUpdater.checkForUpdates();
    });
  } finally {
    server.close();
  }
  // Without this call Squirrel puts the new app in place when this one has quit.
  if (restart) autoUpdater.quitAndInstall();
}

/** `ditto` keeps the links and the signature: https://keith.github.io/xcode-man-pages/ditto.1.html */
export async function zipMacApp(app: string, target: string): Promise<void> {
  await promisify(execFile)('/usr/bin/ditto', [
    '-c',
    '-k',
    '--sequesterRsrc',
    '--keepParent',
    app,
    target,
  ]);
}
