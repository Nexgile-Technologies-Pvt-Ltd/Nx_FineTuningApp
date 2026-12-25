/// <reference lib="dom" />
/** Work of a user in the real engine, for tests that need some. */
import type { Page } from '@playwright/test';

import { expect } from './app';

interface Ask {
  method?: 'GET' | 'POST';
  path: string;
  query?: Record<string, string | number>;
  json?: unknown;
  body?: string;
}
/** Sends a request to the engine from the window. It must succeed. */
export async function ask(page: Page, request: Ask) {
  const answer = await page.evaluate(async (value) => {
    const { status, body } = await window.nx.api.request(value);
    return { status, text: new TextDecoder().decode(body) };
  }, request);
  expect(answer.status, `${request.path}: ${answer.text}`).toBeLessThan(300);
  return answer.text === '' ? null : JSON.parse(answer.text);
}

/** A project with a dataset that came from a file. The marker is in names and in the text. */
export async function fill(page: Page, marker: string): Promise<string> {
  const people = { business_unit: 'Claims', owner_name: 'Ada' };
  const post = (address: string, json: unknown) =>
    ask(page, { method: 'POST', path: `/api/v1${address}`, json });
  const project = await post('/projects', { name: `Triage ${marker}`, ...people });
  const line = await post(`/projects/${project.id}/lines`, {
    name: 'Letters',
    task_description: 'Sort letters by urgency.',
    owner_name: 'Ada',
  });
  const version = await post('/datasets/versions', {
    project_id: project.id,
    line_id: line.id,
    name: 'Letters of March',
  });
  const rows = Array.from({ length: 200 }, (_, number) =>
    JSON.stringify({
      messages: [
        { role: 'user', content: `Letter ${number} about ${marker}` },
        { role: 'assistant', content: number % 2 ? 'urgent' : 'later' },
      ],
    }),
  );
  const file = await ask(page, {
    method: 'POST',
    path: '/api/v1/datasets/files',
    query: { name: 'letters.jsonl' },
    body: rows.join('\n'),
  });
  await post(`/datasets/versions/${version.id}/imports`, {
    digest: file.digest,
    name: 'letters.jsonl',
    settings: { written_by: 'people', licence: 'Own' },
  });
  const imports = () => ask(page, { path: `/api/v1/datasets/versions/${version.id}/imports` });
  await expect.poll(async () => (await imports())[0].state, { timeout: 30_000 }).toBe('succeeded');
  return version.id;
}
