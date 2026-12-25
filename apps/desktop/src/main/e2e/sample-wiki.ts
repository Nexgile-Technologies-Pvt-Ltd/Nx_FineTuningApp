/**
 * A made-up Confluence of a company, with many pages that come slowly. It answers what a sync asks, as
 * https://developer.atlassian.com/server/confluence/rest/ describes. Nothing here ran against a real one.
 */
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { networkInterfaces } from 'node:os';

export interface SampleWiki {
  host: string;
  address: string;
  /** How often a program asked for something. */
  asked(): number;
  close(): Promise<void>;
}

/** An address of this computer that is not the loopback, which no organisation can forbid. */
export const ownAddress = (): string | undefined =>
  Object.values(networkInterfaces())
    .flat()
    .find((it) => it && !it.internal && it.family === 'IPv4')?.address;

const PAGES = 200;
/** All pages together take this long, so that a test can do something in the middle. */
const SECONDS = 60;

export async function startWiki(host: string): Promise<SampleWiki> {
  let asked = 0;
  const space = { id: 1, key: 'CLAIMS', name: 'Claims handling', type: 'global' };
  const page = (id: string) => ({
    id,
    type: 'page',
    title: `Sample rule ${id}`,
    space,
    ancestors: [],
    version: { number: 1, when: '2026-03-01T08:00:00.000+01:00' },
    history: { createdDate: '2026-02-05T08:00:00.000Z' },
    children: { attachment: { results: [], limit: 25 } },
    body: {
      export_view: { value: `<p>Sample: rule ${id} is made up.</p>` },
      storage: { value: `<p>Sample: rule ${id} is made up.</p>` },
    },
  });
  const every = Array.from({ length: PAGES }, (_, number) => page(String(1001 + number)));

  const server = createServer((request, response) => {
    asked += 1;
    const { pathname, searchParams } = new URL(request.url ?? '/', 'http://wiki');
    const part = pathname.replace('/rest/api/', '');
    const answer = (value: object) => {
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify(value));
    };
    if (part === 'space') return answer({ results: [space], _links: {} });
    if (part === 'space/CLAIMS/permissions') return answer([]);
    if (part === 'content/scan') {
      return answer({ results: every.slice(0, Number(searchParams.get('limit'))), _links: {} });
    }
    const one = every.find((it) => part === `content/${it.id}`);
    if (one) return setTimeout(() => answer(one), (SECONDS * 1000) / PAGES);
    response.statusCode = 404;
    return answer({ message: 'Not Found' });
  });
  await new Promise<void>((resolve) => server.listen(0, host, resolve));
  const { port } = server.address() as AddressInfo;
  return {
    host,
    address: `http://${host}:${port}`,
    asked: () => asked,
    close: () =>
      new Promise((resolve) => {
        server.close(() => resolve());
        server.closeAllConnections();
      }),
  };
}
