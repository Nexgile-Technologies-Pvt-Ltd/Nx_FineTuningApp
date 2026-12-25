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
export type Side = Schemas['TraceSide'];
export type Filter = Schemas['CaseFilter-Input'];
export type Choices = Schemas['FilterChoices'];
export type View = Schemas['SavedTraceView'];
export type Overview = Schemas['CaseOverview'];
export type SideCounts = Schemas['SideCounts'];
export type Assigned = Schemas['CasesAssigned'];
export type Case = Schemas['TraceCase'];
export type Sample = Schemas['TraceSample'];
export type SampledCase = Schemas['SampledCase'];
export type BalanceBy = Schemas['BalanceBy'];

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

type At = { cursor: string | null; limit: number; signal: AbortSignal };

export async function loadTraces(
  projectId: string,
  filter: Filter,
  at: At,
): Promise<Page<TraceSummary>> {
  const { states, origins, sides, opinions, ...one } = filter;
  const given = Object.fromEntries(Object.entries(one).filter(([, value]) => value));
  const { items, next_cursor } = await unwrap(
    engine.GET('/api/v1/traces/items', {
      params: {
        query: {
          project_id: projectId,
          limit: at.limit,
          ...(at.cursor ? { cursor: at.cursor } : {}),
          ...given,
          ...(states?.length ? { state: states } : {}),
          ...(origins?.length ? { origin: origins } : {}),
          ...(sides?.length ? { side: sides } : {}),
          ...(opinions?.length ? { opinion: opinions } : {}),
        },
      },
      signal: at.signal,
    }),
  );
  return { items, nextCursor: next_cursor ?? null };
}

const inProject = (projectId: string) => ({ params: { query: { project_id: projectId } } });

export function loadChoices(projectId: string, signal: AbortSignal) {
  return unwrap(engine.GET('/api/v1/traces/choices', { ...inProject(projectId), signal }));
}

export function loadViews(projectId: string, signal: AbortSignal) {
  return unwrap(engine.GET('/api/v1/traces/views', { ...inProject(projectId), signal }));
}

export function saveView(view: Schemas['NewSavedTraceView']) {
  return unwrap(engine.PUT('/api/v1/traces/views', { body: view }));
}

export function deleteView(viewId: string) {
  return unwrap(
    engine.DELETE('/api/v1/traces/views/{view_id}', { params: { path: { view_id: viewId } } }),
  );
}

export function loadOverview(projectId: string, signal: AbortSignal) {
  return unwrap(engine.GET('/api/v1/traces/cases', { ...inProject(projectId), signal }));
}

export function assignCases(body: Schemas['SideForCases']) {
  return unwrap(engine.POST('/api/v1/traces/cases/side', { body }));
}

const oneCase = (caseId: string) => ({ params: { path: { case_id: caseId } } });

export function loadCase(caseId: string, signal: AbortSignal) {
  return unwrap(engine.GET('/api/v1/traces/cases/{case_id}', { ...oneCase(caseId), signal }));
}

export function changeSide(caseId: string, body: Schemas['OtherSide']) {
  return unwrap(engine.PUT('/api/v1/traces/cases/{case_id}/side', { ...oneCase(caseId), body }));
}

export function loadSamples(projectId: string, signal: AbortSignal) {
  return unwrap(engine.GET('/api/v1/traces/samples', { ...inProject(projectId), signal }));
}

export function makeSample(body: Schemas['NewTraceSample']) {
  return unwrap(engine.POST('/api/v1/traces/samples', { body }));
}

export function loadSample(sampleId: string, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/samples/{sample_id}', {
      params: { path: { sample_id: sampleId } },
      signal,
    }),
  );
}

export async function loadSampledCases(sampleId: string, at: At): Promise<Page<SampledCase>> {
  const { items, next_cursor } = await unwrap(
    engine.GET('/api/v1/traces/samples/{sample_id}/cases', {
      params: {
        path: { sample_id: sampleId },
        query: { limit: at.limit, ...(at.cursor ? { cursor: at.cursor } : {}) },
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
