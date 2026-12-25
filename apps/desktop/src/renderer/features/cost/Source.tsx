/** What a cost was paid for: a link to the page of its job or request, where the app has one. */
import { unwrap } from '@nexgile/api-client';
import { useRequest } from '@nexgile/ui';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { useFirstOpenPath } from '../../app/open-paths';
import type { Entry } from './text';

interface Place {
  /** The route of its screen. */
  route: string;
  to: (id: string) => string;
  /** Asks the engine for it, and says what the link is called. */
  name: (id: string, signal: AbortSignal) => Promise<string>;
}

const TRAINING: Place = {
  route: '/training/runs/:id',
  to: (id) => `/training/runs/${id}`,
  name: async (run_id, signal) => {
    const params = { path: { run_id } };
    const run = await unwrap(engine.GET('/api/v1/training/runs/{run_id}', { params, signal }));
    return run.name;
  },
};
const DISTILLATION: Place = {
  route: '/distill/runs/:id',
  to: (id) => `/distill/runs/${id}`,
  name: async (run_id, signal) => {
    const params = { path: { run_id } };
    const run = await unwrap(engine.GET('/api/v1/distill/runs/{run_id}', { params, signal }));
    return run.name;
  },
};
const TEST_RUN: Place = {
  route: '/evaluation/runs/:id',
  to: (id) => `/evaluation/runs/${id}`,
  name: async (run_id, signal) => {
    const params = { path: { run_id } };
    const run = await unwrap(engine.GET('/api/v1/evaluation/runs/{run_id}', { params, signal }));
    return `Test run of ${run.test_set_name}`;
  },
};
/** The router keeps for some time why each request of an agent went to its model. */
const DECISION: Place = {
  route: '/router/log',
  to: (id) => `/router/log?entry=${id}`,
  name: async (entry_id, signal) => {
    const params = { path: { entry_id } };
    await unwrap(engine.GET('/api/v1/router/log/entries/{entry_id}', { params, signal }));
    return 'Open it in the decision log';
  },
};

const PLACES: Record<Entry['source_kind'], Partial<Record<Entry['activity'], Place>>> = {
  job: { training: TRAINING, generation: DISTILLATION, evaluation: TEST_RUN },
  request: { serving: DECISION },
};

export function Source({ entry }: { entry: Entry }) {
  const place = PLACES[entry.source_kind][entry.activity];
  const isOpen = useFirstOpenPath()(place?.route ?? '') !== null;
  if (!place || !isOpen) return <code>{entry.source_id}</code>;
  return <SourceLink id={entry.source_id} place={place} />;
}

/** Asks first, so that no link leads to nothing: trying out a judge is a job without a page. */
function SourceLink({ id, place }: { id: string; place: Place }) {
  const name = useRequest((signal) => place.name(id, signal), [id, place]);
  if (name.status !== 'ready') return <code>{id}</code>;
  return <Link to={place.to(encodeURIComponent(id))}>{name.data}</Link>;
}
