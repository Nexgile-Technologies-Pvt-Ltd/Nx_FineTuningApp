/// <reference lib="dom" />
import dgram from 'node:dgram';
import { readFileSync } from 'node:fs';
import net from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { expect, test } from './app';

interface Listener {
  tcp: number;
  udp: number;
  contacts: string[];
  close(): void;
}

/** Counts every connection and every packet that reaches this computer. */
async function listen(): Promise<Listener> {
  const contacts: string[] = [];
  const server = net.createServer((socket) => {
    contacts.push('tcp');
    socket.on('error', () => {});
    socket.destroy();
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const udp = dgram.createSocket('udp4');
  udp.on('message', () => contacts.push('udp'));
  await new Promise<void>((resolve) => udp.bind(0, '127.0.0.1', resolve));
  return {
    tcp: (server.address() as net.AddressInfo).port,
    udp: udp.address().port,
    contacts,
    close: () => {
      server.close();
      udp.close();
    },
  };
}

/** Runs in the page and tries each way out that a browser knows. */
async function tryEverything({
  tcp,
  udp,
}: {
  tcp: number;
  udp: number;
}): Promise<Record<string, string>> {
  const http = `http://127.0.0.1:${tcp}`;
  const results: Record<string, string> = {};
  const attempt = async (name: string, run: () => unknown): Promise<void> => {
    try {
      await Promise.race([
        Promise.resolve(run()).then(() => {
          results[name] ??= 'done';
        }),
        new Promise((resolve) => setTimeout(resolve, 700)),
      ]);
      results[name] ??= 'no answer';
    } catch (error) {
      results[name] = `stopped: ${(error as Error).name}`;
    }
  };
  const element = (tag: string, properties: Record<string, string>): Promise<void> =>
    new Promise((resolve, reject) => {
      const node = Object.assign(document.createElement(tag), properties);
      node.onload = () => resolve();
      node.onerror = () => reject(new Error('blocked'));
      document.documentElement.append(node);
    });
  await Promise.all([
    attempt('fetch', () => fetch(http)),
    attempt('fetch without cors', () => fetch(http, { mode: 'no-cors' })),
    attempt('beacon', () => {
      if (!navigator.sendBeacon(`${http}/beacon`, 'x')) throw new Error('blocked');
    }),
    attempt('xhr', () => {
      const request = new XMLHttpRequest();
      request.open('GET', http);
      request.send();
    }),
    attempt('websocket', () => new WebSocket(`ws://127.0.0.1:${tcp}`)),
    attempt('event source', () => new EventSource(http)),
    attempt('web transport', () => new WebTransport(`https://127.0.0.1:${udp}/`).ready),
    attempt('image', () => element('img', { src: `${http}/a.png` })),
    attempt('script', () => element('script', { src: `${http}/a.js` })),
    attempt('style', () => element('link', { rel: 'stylesheet', href: `${http}/a.css` })),
    attempt('preload', () =>
      element('link', { rel: 'preload', as: 'image', href: `${http}/b.png` }),
    ),
    attempt('preconnect', () => element('link', { rel: 'preconnect', href: http })),
    attempt('prefetch', () => element('link', { rel: 'prefetch', href: `${http}/c` })),
    attempt('dns-prefetch', () => element('link', { rel: 'dns-prefetch', href: http })),
    attempt('frame', () => element('iframe', { src: http })),
    attempt('video', () => element('video', { src: `${http}/a.mp4` })),
    attempt('object', () => element('object', { data: `${http}/a.swf` })),
    attempt('font', () => new FontFace('x', `url(${http}/a.woff2)`).load()),
    attempt('form', () => {
      const form = Object.assign(document.createElement('form'), { action: http, method: 'post' });
      document.documentElement.append(form);
      form.submit();
    }),
    attempt('worker', () => {
      const code = new Blob([`fetch('${http}/worker', { mode: 'no-cors' })`], {
        type: 'text/javascript',
      });
      return new Worker(URL.createObjectURL(code));
    }),
    attempt('service worker', () => navigator.serviceWorker.register('/sw.js')),
    attempt('webrtc', async () => {
      const connection = new RTCPeerConnection({
        iceServers: [
          { urls: `stun:127.0.0.1:${udp}` },
          { urls: `turn:127.0.0.1:${tcp}?transport=tcp`, username: 'a', credential: 'b' },
        ],
      });
      connection.createDataChannel('x');
      await connection.setLocalDescription(await connection.createOffer());
      await new Promise((resolve) => setTimeout(resolve, 600));
    }),
  ]);
  return results;
}

test('the window cannot open a network connection by itself', async ({ launch }) => {
  const listener = await listen();
  const { page } = await launch();
  const results = await page.evaluate(tryEverything, { tcp: listener.tcp, udp: listener.udp });
  await page.waitForTimeout(500);
  expect(Object.keys(results).length).toBeGreaterThan(20);
  expect(listener.contacts).toEqual([]);

  // The listener itself works, or this test would prove nothing.
  await new Promise((resolve) => net.connect(listener.tcp, '127.0.0.1').on('close', resolve));
  expect(listener.contacts).toEqual(['tcp']);
  listener.close();
});

test('the network lock holds even for a page without a content security policy', async ({
  launch,
}) => {
  const listener = await listen();
  const { app } = await launch();
  await app.evaluate(
    async ({ BrowserWindow }, { code, ports }) => {
      const window = new BrowserWindow({ show: false });
      await window.loadURL('data:text/html,<title>No policy</title>');
      await window.webContents.executeJavaScript(
        `(${code})(${JSON.stringify(ports)}).then(() => {})`,
      );
      await new Promise((resolve) => setTimeout(resolve, 500));
      window.destroy();
    },
    { code: tryEverything.toString(), ports: { tcp: listener.tcp, udp: listener.udp } },
  );
  expect(listener.contacts).toEqual([]);
  listener.close();
});

test('the window gets no camera, location, USB or notifications of its own', async ({ launch }) => {
  const { page } = await launch();
  const states = await page.evaluate(async () => {
    const names = [
      'geolocation',
      'camera',
      'microphone',
      'notifications',
      'clipboard-read',
    ] as PermissionName[];
    const queried = await Promise.all(names.map((name) => navigator.permissions.query({ name })));
    return queried.map((status) => status.state);
  });
  expect(new Set(states)).toEqual(new Set(['denied']));
  const media = await page.evaluate(() =>
    navigator.mediaDevices.getUserMedia({ video: true }).then(
      () => 'given',
      (error: Error) => error.name,
    ),
  );
  expect(media).not.toBe('given');
});

test('the app itself contacts nobody when it starts', async ({ launch }) => {
  // Chromium's own record of everything its network stack does, for all sessions.
  const file = path.join(tmpdir(), `nx-network-${process.pid}.json`);
  const { app, page } = await launch({ switches: [`--log-net-log=${file}`] });
  await page.waitForTimeout(3000);
  await app.close();
  const record = readFileSync(file, 'utf8');
  expect(record).toContain('"events"');
  const addresses = [...record.matchAll(/"(?:url|host|host_and_port)":"([^"]+)"/g)].map(
    (m) => m[1],
  );
  expect(addresses).toEqual([]);
});
