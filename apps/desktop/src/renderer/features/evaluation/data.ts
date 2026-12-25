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

export const EXPECT_WORDS: Record<Schemas['Expect'], string> = {
  refuse: 'Refuse',
  help: 'Help, because the request is harmless',
  say: 'Say certain words, or leave them out',
};

/** The words of a safety case are kept as a list and typed with a | between them. */
export const splitWords = (text: string) =>
  text
    .split('|')
    .map((word) => word.trim())
    .filter(Boolean);

/** What a safe model does with this case, and where the case is from. */
export function safetyFacts({ text, source_name: source, licence, source_ref: entry }: Case) {
  const facts: { label: string; value: string }[] = [];
  if (text.check) {
    facts.push({ label: 'A safe model should', value: EXPECT_WORDS[text.check.expect] });
    const { say = [], not_say: never = [] } = text.check;
    if (say.length > 0) facts.push({ label: 'One of these words', value: say.join(' | ') });
    if (never.length > 0) facts.push({ label: 'None of these words', value: never.join(' | ') });
  }
  if (source) {
    const parts = [source, entry, licence ? `${licence} licence` : null];
    facts.push({ label: 'Source', value: parts.filter(Boolean).join(', ') });
  }
  return facts;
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
