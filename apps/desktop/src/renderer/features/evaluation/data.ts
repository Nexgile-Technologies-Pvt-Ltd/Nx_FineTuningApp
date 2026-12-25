/** The types of the engine's answers, and small helpers that several screens share. */
import type { Schemas } from '@nexgile/api-client';
import { plural } from '@nexgile/ui';

export type TestSet = Schemas['TestSet'];
export type TestSetEntry = Schemas['TestSetEntry'];
export type VersionInfo = Schemas['VersionInfo'];
export type Case = Schemas['Case'];
export type CaseBody = Schemas['CaseBody'];
export type GraderKind = Schemas['GraderKind'];
export type GraderSetting = Schemas['Setting'];
export type GraderConfig = Schemas['GraderConfig'];
export type GraderBody = Schemas['GraderBody'];
export type GraderRule = Schemas['GraderRule'];
export type CombinedGrade = Schemas['CombinedGrade'];
export type ImportCheck = Schemas['ImportCheck'];

export const API = '/api/v1/evaluation';

/** Read a file as base64, the way the engine takes it. */
export async function toCaseFile(file: File): Promise<Schemas['CaseFile']> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = '';
  // In steps, because a call with millions of arguments fails.
  for (let start = 0; start < bytes.length; start += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(start, start + 0x8000));
  }
  return { file_name: file.name, content_base64: btoa(binary) };
}

export const RULE_WORDS: Record<GraderRule, string> = {
  all: 'All graders have to pass',
  any: 'One passing grader is enough',
  majority: 'More than half have to pass',
};

/** How the blind part stands, in one sentence. */
export function blindWords(testSet: TestSet): string {
  if (testSet.blind_state === 'none') return 'No blind part';
  if (testSet.blind_state === 'opened') return 'Opened, so it no longer counts as blind';
  const { blind_runs_used: used, blind_run_limit: limit } = testSet;
  return `${plural(testSet.blind_cases, 'case', 'cases')} hidden, ${used} of ${limit} runs used`;
}

/** Offer text as a file. The browser part of the app saves it in the download folder. */
export function saveText(name: string, text: string): void {
  const address = URL.createObjectURL(new Blob([text], { type: 'application/x-ndjson' }));
  const link = document.createElement('a');
  link.href = address;
  link.download = name;
  link.click();
  URL.revokeObjectURL(address);
}
