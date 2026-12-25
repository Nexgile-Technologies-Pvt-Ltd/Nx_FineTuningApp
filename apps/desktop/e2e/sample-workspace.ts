import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { APIRequestContext } from '@playwright/test';

/**
 * Fills the workspace of a test with made-up things, through the same requests that the screens
 * send, so that screens of one thing have something to show. A module that is switched off, or
 * that needs a model for its next step, is left out.
 *
 * Returns the address of each screen that has content now: its route, and then the address.
 */
export async function fillWorkspace(request: APIRequestContext): Promise<Map<string, string>> {
  const known = new Map<string, string>();
  const send = async (method: 'get' | 'post' | 'put', path: string, data?: object) => {
    const answer = await request[method](`/api/v1${path}`, data ? { data } : {});
    if (!answer.ok()) throw new Error(`${method} ${path}: ${answer.status()}`);
    return answer.json();
  };
  /** Asks again until there is an answer, for up to ten seconds. */
  const wait = async <T>(ask: () => Promise<T | undefined>): Promise<T> => {
    for (let tries = 0; tries < 40; tries += 1) {
      const found = await ask();
      if (found) return found;
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
    throw new Error('It did not come in time.');
  };
  const attempt = async (fill: () => Promise<void>) => {
    try {
      await fill();
    } catch {
      // The routes stay unknown, and the test says which screens it has seen without content.
    }
  };

  const owner_name = 'Dana (made up)';
  const project = await send('post', '/projects', {
    name: `Sample: Accessibility ${Date.now()}${Math.floor(Math.random() * 1000)}`,
    business_unit: 'Sample: Insurance',
    owner_name,
  });
  const line = await send('post', `/projects/${project.id}/lines`, {
    name: 'Claims triage',
    task_description: 'Sort claims by urgency.',
    owner_name,
  });
  const at = (path: string) => `#${path}?project=${project.id}`;
  known.set('project', project.id);
  known.set('/projects/lines/:id', at(`/projects/lines/${line.id}`));
  known.set('/projects/lines/:id/guide', at(`/projects/lines/${line.id}/guide`));
  known.set('/evaluation/lines/:lineId/rules', at(`/evaluation/lines/${line.id}/rules`));
  known.set('/monitoring/lines/:id', at(`/monitoring/lines/${line.id}`));
  known.set('/cost/months/:month', at(`/cost/months/${new Date().toISOString().slice(0, 7)}`));

  await attempt(async () => {
    const version = await send('post', '/datasets/versions', {
      project_id: project.id,
      line_id: line.id,
      name: 'Sample claims',
    });
    known.set('/datasets/versions/:id', at(`/datasets/versions/${version.id}`));
    known.set('/datasets/versions/:id/review', at(`/datasets/versions/${version.id}/review`));
    for (const number of [1, 2, 3]) {
      await send('post', `/datasets/versions/${version.id}/rows`, {
        messages: [
          { role: 'user', content: `Sample question ${number}?` },
          { role: 'assistant', content: `Sample answer ${number}. It is made up.` },
        ],
      });
    }
  });

  await attempt(async () => {
    const set = await send('post', '/evaluation/test-sets', {
      line_id: line.id,
      name: 'Sample questions',
      cases: [1, 2, 3].map((number) => ({
        question: `Sample question ${number}?`,
        reference: `Sample answer ${number}`,
        slice: number === 1 ? 'Water damage' : 'Theft',
      })),
    });
    known.set('/evaluation/test-sets/:id', at(`/evaluation/test-sets/${set.id}`));
  });

  await attempt(async () => {
    const folder = mkdtempSync(join(tmpdir(), 'nx-sample-files-'));
    for (const number of [1, 2]) {
      const text = 'The water came through the roof during the storm, so the claim was opened.';
      writeFileSync(join(folder, `letter ${number}.txt`), `Made-up letter ${number}.\n\n${text}\n`);
    }
    writeFileSync(join(folder, 'empty.txt'), '');
    const source = await send('post', '/sources/connections', {
      project_id: project.id,
      name: 'Sample folder',
      kind: 'local_folder',
      settings: { folder },
    });
    for (const part of ['', '/place', '/scope']) {
      known.set(
        `/sources/connections/:sourceId${part}`,
        at(`/sources/connections/${source.id}${part}`),
      );
    }
    // Documents come in only after a decision. It is the test's own workspace with its own files.
    // The first attempt is refused, and that puts the question to the owner.
    await request.post(`/api/v1/sources/connections/${source.id}/syncs`, { data: {} });
    const gate = await wait(async () => {
      const { items } = await send('get', `/registry/gates?project_id=${project.id}&state=open`);
      return items[0] as { id: string } | undefined;
    });
    known.set('/registry/gates/:id', at(`/registry/gates/${gate.id}`));
    const { seen } = await send('get', `/registry/gates/${gate.id}`);
    const reason = 'Made-up files of a test';
    await send('post', `/registry/gates/${gate.id}/decision`, { seen, approve: true, reason });
    await send('post', `/sources/connections/${source.id}/syncs`, {});
    const { id } = await wait(async () => {
      const { items } = await send('get', `/sources/documents?project_id=${project.id}`);
      return items.find((it: { state: string }) => it.state === 'ready');
    });
    known.set('/sources/documents/:documentId', at(`/sources/documents/${id}`));
    known.set('/curation/privacy/documents/:id', at(`/curation/privacy/documents/${id}`));
  });
  return known;
}
