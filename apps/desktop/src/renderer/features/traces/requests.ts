/** The calls to `/api/v1/traces`. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import type { Page } from '@nexgile/ui';
import { engine } from '../../app/engine';

export type Agent = Schemas['CapturedAgent'];
export type Capture = Schemas['CaptureSettings'];
export type Numbers = Schemas['TraceNumbers'];
export type TraceSummary = Schemas['TraceSummary'];
export type TraceDetails = Schemas['TraceDetails'];
export type Message = Schemas['MessageView'];
export type State = Schemas['TraceState'];
export type Origin = Schemas['Origin'];
export type LeftOut = Schemas['TraceLeftOut'];
export type ImportFile = Schemas['ImportFile'];
export type ImportSettings = Schemas['TraceImportSettings'];
export type ImportTrial = Schemas['ImportTrial'];
export type TraceImport = Schemas['TraceImport'];

export function loadAgents(projectId: string, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/agents', {
      params: { query: { project_id: projectId } },
      signal,
    }),
  );
}

export function saveCapture(agentId: string, settings: Capture) {
  return unwrap(
    engine.PUT('/api/v1/traces/agents/{agent_id}/capture', {
      params: { path: { agent_id: agentId } },
      body: settings,
    }),
  );
}

export function loadNumbers(projectId: string, agentId: string | null, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/counts', {
      params: { query: { project_id: projectId, ...(agentId ? { agent_id: agentId } : {}) } },
      signal,
    }),
  );
}

export interface Wanted {
  projectId: string;
  agentId: string | null;
  state: State | null;
  origin: Origin | null;
}

export async function loadTraces(
  wanted: Wanted,
  at: { cursor: string | null; limit: number; signal: AbortSignal },
): Promise<Page<TraceSummary>> {
  const { items, next_cursor } = await unwrap(
    engine.GET('/api/v1/traces/items', {
      params: {
        query: {
          project_id: wanted.projectId,
          limit: at.limit,
          ...(at.cursor ? { cursor: at.cursor } : {}),
          ...(wanted.agentId ? { agent_id: wanted.agentId } : {}),
          ...(wanted.state ? { state: [wanted.state] } : {}),
          ...(wanted.origin ? { origin: [wanted.origin] } : {}),
        },
      },
      signal: at.signal,
    }),
  );
  return { items, nextCursor: next_cursor ?? null };
}

export function loadTrace(traceId: string, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/items/{trace_id}', {
      params: { path: { trace_id: traceId } },
      signal,
    }),
  );
}

export function deleteTrace(traceId: string) {
  return unwrap(
    engine.DELETE('/api/v1/traces/items/{trace_id}', { params: { path: { trace_id: traceId } } }),
  );
}

export function loadImports(projectId: string, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/imports', {
      params: { query: { project_id: projectId } },
      signal,
    }),
  );
}

const oneImport = (importId: string) => ({ params: { path: { import_id: importId } } });

export function tryImport(importId: string, settings: ImportSettings, signal: AbortSignal) {
  return unwrap(
    engine.POST('/api/v1/traces/imports/{import_id}/trial', {
      ...oneImport(importId),
      body: settings,
      signal,
    }),
  );
}

export function startImport(importId: string, settings: ImportSettings) {
  return unwrap(
    engine.POST('/api/v1/traces/imports/{import_id}/start', {
      ...oneImport(importId),
      body: settings,
    }),
  );
}

export function cancelImport(importId: string) {
  return unwrap(engine.DELETE('/api/v1/traces/imports/{import_id}', oneImport(importId)));
}
