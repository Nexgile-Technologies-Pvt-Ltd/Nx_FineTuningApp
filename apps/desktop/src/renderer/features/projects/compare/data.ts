/** Puts what the engine answers into the shape of the charts, and pairs the cases of two tests. */
import type { Schemas } from '@nexgile/api-client';
import type {
  AgreementData,
  AgreementPart,
  LayerData,
  PrecisionBuild,
  PrecisionData,
  TeacherSteps,
} from '@nexgile/ui/charts';

export type Precisions = Schemas['Precisions'];
export type BuildColumn = Schemas['BuildColumn'];
export type Taught = Schemas['StudentAndTeacher'];
export type TestUsed = Schemas['TestUsed'];
export type RunCaseEntry = Schemas['RunCaseEntry'];
export type LayerChanges = Schemas['LayerChanges'];
export type LayerVersion = Schemas['LayerVersion'];

/** "“Claims questions”, version 3". */
export const testWords = (test: TestUsed) => `${test.name}, version ${test.version}`;

const buildOf = (one: BuildColumn): PrecisionBuild => ({
  ...one,
  memory:
    one.memory_bytes === null
      ? null
      : { bytes: Number(one.memory_bytes), isMeasured: one.memory_is_measured },
  speed: one.speed && {
    tokensPerSecond: one.speed.tokens_per_second,
    device: one.speed.device,
    measuredAt: one.speed.measured_at,
  },
});

export const precisionData = (found: Precisions): PrecisionData => ({
  builds: found.builds.map(buildOf),
  testSet: found.test && testWords(found.test),
  madeUp: found.is_sample_data,
});

/** Null when the answers to the test cannot be compared. The engine then says why. */
export function agreementData(found: Taught): AgreementData | null {
  if (!found.overall || !found.test) return null;
  return {
    student: found.student ?? 'the student',
    teacher: found.teacher ?? 'the teacher',
    testSet: testWords(found.test),
    overall: found.overall,
    slices: found.slices,
    madeUp: found.is_sample_data,
  };
}

export const stepsData = (found: Taught): TeacherSteps => ({
  name: found.runs.find((run) => run.id === found.run_id)?.name ?? 'the distillation',
  steps: found.steps,
  tokenSteps: found.token_steps,
  heldBackRows: found.held_back_rows,
  hasExpertRows: found.has_expert_rows,
  madeUp: found.is_sample_data,
});

/** Only the adapters that could be measured. For the others the engine says what is missing. */
export const layerData = (found: LayerChanges): LayerData => ({
  baseName: found.changes[0]?.base_name ?? 'the base model',
  adapters: found.changes.flatMap((change) =>
    change.unmeasured || change.total === null
      ? []
      : [
          {
            id: change.version_id,
            name: change.name,
            total: change.total,
            layers: change.layers,
            layersKnown: change.layers_known,
            outside: change.outside,
            notMeasured: change.not_measured,
          },
        ],
  ),
  madeUp: found.is_sample_data,
});

// --- The same cases in two tests ------------------------------------------------------------------

export interface PairedCase {
  id: string;
  question: string;
  slice: string;
  first: boolean;
  second: boolean;
}

const isRight = (entry: RunCaseEntry) => entry.results['subject'] === 'passed';
const isDecided = (entry: RunCaseEntry) => isRight(entry) || entry.results['subject'] === 'failed';

/**
 * Both answered the same cases. As in the comparison of the engine, a case without a result of the
 * second one is left out, and one without a result of the first one counts as wrong.
 */
export function pairCases(
  first: readonly RunCaseEntry[],
  second: readonly RunCaseEntry[],
): PairedCase[] {
  const others = new Map(second.map((entry) => [entry.case_id, entry]));
  return first.flatMap((entry) => {
    const other = others.get(entry.case_id);
    if (!other || !isDecided(other)) return [];
    return [
      {
        id: entry.case_id,
        question: entry.question,
        slice: entry.slice,
        first: isRight(entry),
        second: isRight(other),
      },
    ];
  });
}

/** The student is the first one, and the teacher the second one. */
export const partOf = ({ first, second }: PairedCase): AgreementPart =>
  first ? (second ? 'both_right' : 'only_student') : second ? 'only_teacher' : 'both_wrong';
