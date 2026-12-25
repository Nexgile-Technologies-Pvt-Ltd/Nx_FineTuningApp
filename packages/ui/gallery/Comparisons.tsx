import BUILDS from '../../../fixtures/compare/precisions.json';
import TAUGHT from '../../../fixtures/compare/student-and-teacher.json';

import { KeyValueList, SampleDataNotice } from '../src';
import {
  type AgreementData,
  Chart,
  type PrecisionBuild,
  type PrecisionData,
  precisionMemoryChart,
  precisionScoresChart,
  precisionSpeedChart,
  type TeacherSteps,
  teacherAgreementChart,
  teacherStepsChart,
} from '../src/charts';

const { value: BUILT } = BUILDS;
const { value: LEARNED } = TAUGHT;

export const PRECISIONS: PrecisionData = {
  testSet: `${BUILT.test.name}, version ${BUILT.test.version}`,
  madeUp: BUILT.is_sample_data,
  builds: BUILT.builds.map((build) => ({
    ...(build as Omit<PrecisionBuild, 'memory' | 'speed'>),
    memory: { bytes: Number(build.memory_bytes), isMeasured: build.memory_is_measured },
    speed: {
      tokensPerSecond: build.speed.tokens_per_second,
      device: build.speed.device,
      measuredAt: build.speed.measured_at,
    },
  })),
};

const AGREEMENT: AgreementData = {
  student: LEARNED.student,
  teacher: LEARNED.teacher,
  testSet: `${LEARNED.test.name}, version ${LEARNED.test.version}`,
  overall: LEARNED.overall,
  slices: LEARNED.slices,
  madeUp: LEARNED.is_sample_data,
};

const STEPS: TeacherSteps = {
  name: 'Sample distillation',
  steps: LEARNED.steps,
  tokenSteps: [],
  heldBackRows: LEARNED.held_back_rows,
  hasExpertRows: LEARNED.has_expert_rows,
  madeUp: LEARNED.is_sample_data,
};

const opened = (label: string, value: string) => <KeyValueList items={[{ label, value }]} />;
const memoryChart = precisionMemoryChart((build) => opened('Build', build.name));
const speedChart = precisionSpeedChart((build) => opened('Build', build.name));
const scoresChart = precisionScoresChart(({ build, slice }) =>
  opened(build.name, slice ?? 'All cases'),
);
const agreementChart = teacherAgreementChart(({ part, slice }) =>
  opened(part, slice ?? 'All cases'),
);
const stepsChart = teacherStepsChart((step) => opened('Step', String(step)));

/** The app has them on the page of a model line. */
export function ComparisonExamples() {
  return (
    <>
      <SampleDataNotice />
      <div className="g-charts">
        <Chart chart={scoresChart} data={PRECISIONS} />
        <Chart chart={memoryChart} data={PRECISIONS} />
        <Chart chart={speedChart} data={PRECISIONS} />
        <Chart chart={agreementChart} data={AGREEMENT} />
        <Chart chart={stepsChart} data={STEPS} />
      </div>
    </>
  );
}
