/** What the tests of these screens share: made-up data, and an engine that is played. */
import { cleanup, render } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useParams, useSearchParams } from 'react-router';
import { afterEach, beforeAll, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import type { FeatureRoute } from '../../app/feature';
import type { Row, RowDetails, Version, VersionDetails } from './api';
import feature from './feature';

// Made-up data.
export const ID = '01900000-0000-7000-8000-0000000000a1';
export const ROW = '01900000-0000-7000-8000-0000000000b1';
export const BASE = '/api/v1/datasets';

export const version: Version = {
  id: ID,
  dataset_id: '01900000-0000-7000-8000-0000000000d1',
  dataset_name: 'Sample questions',
  number: 2,
  state: 'draft',
  project_id: '01900000-0000-7000-8000-000000000001',
  line_id: null,
  created_at: '2026-12-25T09:00:00Z',
  row_count: 1,
  digest: null,
  frozen_at: null,
  frozen_by: null,
  parent_version_id: null,
  kinds: ['chat'],
  rows_by_split: { train: 1 },
  rows_by_category: { Hail: 1 },
  rows_by_check: { failed: 1 },
  synthetic_count: 1,
  synthetic_in_test: 0,
  synthetic_in_test_reason: null,
  rows_by_purpose: { answer: 1 },
  teachers: [],
};

export const details: VersionDetails = {
  version,
  blockers: [],
  uses: [],
  overlap: {
    rows_checked: 1,
    cases_checked: 0,
    found: 0,
    open: 0,
    complete: true,
    checked_at: '2026-12-25T09:00:00Z',
    out_of_date: false,
  },
  kept_overlap_reasons: [],
  split: null,
};

export const row: Row = {
  row_id: ROW,
  position: 1,
  kind: 'chat',
  hidden: false,
  messages: [
    { role: 'user', content: 'What does it pay for hail?', learn: true },
    { role: 'assistant', content: 'The repair.', learn: true },
  ],
  chosen: [],
  rejected: [],
  preference: null,
  category: 'Hail',
  split: 'train',
  origin: 'teacher',
  purpose: 'answer',
  synthetic: true,
  source: 'Sample policy.pdf',
  source_count: 1,
  teacher: 'sample-teacher',
  written_by: null,
  written_at: null,
  check: 'failed',
  review: 'unreviewed',
  left_out: null,
};

export const rowDetails: RowDetails = {
  row,
  original: null,
  written: 'Written by the model sample-teacher',
  teacher: null,
  rejected_teacher: null,
  passages: [
    {
      chunk_id: 'c1',
      chunk_digest: 'd'.repeat(64),
      chunk_text: null,
      document_id: 'doc',
      document_name: 'Sample policy.pdf',
      document_version: '3',
      document_digest: 'e'.repeat(64),
      folder: '/Sample',
      page: 4,
      last_page: null,
      heading: null,
      start: null,
      end: null,
      state: 'missing',
      note: 'This document was deleted.',
    },
  ],
  support: null,
  review: null,
};

export type Answer = [status: number, body: unknown];

/** The whole path of a request to another module, because `playEngine` shortens only ours. */
const CATALOGUE = '/api/v1/catalogue';

/** The answers of the catalogue for one teacher, which the licence gate allows or refuses. */
export function teacher(allowed: boolean) {
  return {
    [`GET ${CATALOGUE}/models`]: [
      200,
      {
        items: [{ id: 'sample-teacher', name: 'Sample teacher', sample_data: true }],
        released_on: '2026-12-25',
        blocked_count: 0,
      },
    ] as Answer,
    [`POST ${CATALOGUE}/check`]: [
      200,
      {
        allowed,
        reason: allowed ? 'The licence allows it.' : 'The terms forbid it.',
        next_step: 'Attach an approval.',
        terms_name: 'Sample terms',
        terms_version: '1',
        approved_by: null,
        warnings: [],
        note: 'This is not legal advice.',
      },
    ] as Answer,
    'GET /model-place': [
      200,
      { needs: 'nothing', detail: 'A model server on this computer answers.', next_step: '' },
    ] as Answer,
  };
}

/** Play the engine. Each key is a method and a path without what comes after the question mark. */
export function playEngine(answers: Record<string, Answer | (() => Answer)>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const found = answers[`${method} ${path.split('?')[0]?.replace(BASE, '')}`];
    const [status, body] = (typeof found === 'function' ? found() : found) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request } as unknown as typeof window.nx;
  return request;
}

/** What the screen sent last with a method to a path with this end. */
export function sent(request: ReturnType<typeof playEngine>, method: string, end: string) {
  const call = request.mock.calls.findLast(
    ([it]) => it.method === method && it.path.endsWith(end),
  )?.[0];
  return call && JSON.parse(String(call.body));
}

function Screen({ route }: { route: FeatureRoute }) {
  const params = useParams() as Record<string, string>;
  const [query] = useSearchParams();
  return <route.screen params={params} query={query} />;
}

export function open(path: string) {
  const router = createMemoryRouter(
    feature.routes.map((route) => ({ path: route.path, element: <Screen route={route} /> })),
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

export const one = (item: unknown) => ({ items: [item], next_cursor: null });

/** Call this at the top of each test file. */
export function prepare(): void {
  beforeAll(() => {
    // jsdom does not lay anything out and has no dialogs.
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', { get: () => 600 });
    HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
      this.open = true;
    };
    HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
      this.open = false;
    };
  });

  afterEach(() => {
    cleanup();
    window.nx = undefined;
  });
}
