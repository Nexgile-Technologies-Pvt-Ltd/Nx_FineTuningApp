/** The words for the check of an AI judge, so that each screen says the same. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  ErrorState,
  formatNumber,
  formatShare,
  Notice,
  type Problem,
  Progress,
  StatusLabel,
  type Tone,
  toProblem,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';

export type JudgeReport = Schemas['JudgeReport'];
export type JudgeMeasure = Schemas['JudgeMeasure'];
export type LabelTask = Schemas['LabelTask'];

const STATUS: Record<JudgeReport['status'], { tone: Tone; words: string }> = {
  valid: { tone: 'good', words: 'Checked' },
  not_enough: { tone: 'warn', words: 'Not enough labels' },
  failed: { tone: 'bad', words: 'Not good enough' },
  not_compared: { tone: 'warn', words: 'Not checked yet' },
  changed: { tone: 'warn', words: 'Changed, check it again' },
};

export function JudgeStatusLabel({ status }: { status: JudgeReport['status'] }) {
  return <StatusLabel tone={STATUS[status].tone}>{STATUS[status].words}</StatusLabel>;
}

/** Each measure is told by its mistakes. A wrong answer that passes is the dangerous one. */
export const MEASURE_WORDS: Record<
  JudgeMeasure['name'],
  { title: string; of: string; about: string }
> = {
  finds_wrong: {
    title: 'Wrong answers that it passed',
    of: 'answers that people call wrong',
    about: 'The dangerous mistake: a wrong answer counts as right.',
  },
  accepts_right: {
    title: 'Right answers that it refused',
    of: 'answers that people call right',
    about: 'A good version looks worse than it is.',
  },
  keeps_length: {
    title: 'Refused answers that passed when they were longer',
    of: 'refused answers',
    about: 'The judge got the same content three times in one answer.',
  },
  keeps_order: {
    title: 'Verdicts that changed with the order',
    of: 'answers',
    about: 'The judge got the answer first and the question last.',
  },
};

const VERDICT: Record<JudgeMeasure['verdict'], { tone: Tone; words: string }> = {
  passed: { tone: 'good', words: 'Good enough' },
  failed: { tone: 'bad', words: 'Too many' },
  not_enough: { tone: 'warn', words: 'Not enough labels' },
};

export function MeasureLabel({ measure }: { measure: JudgeMeasure }) {
  return (
    <StatusLabel tone={VERDICT[measure.verdict].tone}>{VERDICT[measure.verdict].words}</StatusLabel>
  );
}

/** "2 of 30". */
export const mistakesWords = ({ score }: JudgeMeasure) =>
  `${formatNumber(score.failed)} of ${formatNumber(score.cases)}`;

/** The range of the share of mistakes. The engine gives the share of the good ones. */
export function mistakesRange({ score }: JudgeMeasure): string {
  const { interval } = score;
  if (!interval) return 'No range, because there are no labels for it';
  return `Between ${formatShare(1 - interval.high)} and ${formatShare(1 - interval.low)}, with ${formatShare(interval.confidence)} confidence`;
}

export const isComparing = (report: JudgeReport) =>
  report.work?.state === 'queued' || report.work?.state === 'running';

interface CompareProps {
  testSetId: string;
  report: JudgeReport;
  onChanged: () => void;
}

/** Starts the comparison, shows how far it is, and stops it. */
export function CompareJudge({ testSetId, report, onChanged }: CompareProps) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const { work } = report;

  async function act(what: () => Promise<unknown>) {
    setBusy(true);
    setProblem(null);
    try {
      await what();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
      onChanged();
    }
  }

  const start = () =>
    act(() =>
      unwrap(
        engine.POST('/api/v1/evaluation/test-sets/{test_set_id}/judges/{grader_id}/compare', {
          params: { path: { test_set_id: testSetId, grader_id: report.grader_id } },
        }),
      ),
    );

  if (work && isComparing(report)) {
    return (
      <div className="nx-stack">
        <Progress
          label="The judge looks at the labelled answers"
          value={work.total > 0 ? Math.min(1, work.done / work.total) : null}
          detail={`${formatNumber(work.done)} of ${formatNumber(work.total)}`}
        />
        <div>
          <Button
            size="small"
            busy={busy}
            onClick={() =>
              void act(() =>
                unwrap(
                  engine.POST('/api/v1/evaluation/judge-checks/{check_id}/cancel', {
                    params: { path: { check_id: work.id } },
                  }),
                ),
              )
            }
          >
            Stop comparing
          </Button>
        </div>
      </div>
    );
  }
  return (
    <div className="nx-stack">
      {work?.state === 'failed' && (
        <Notice tone="bad" title="The last comparison stopped">
          {work.problem} What the judge said until then is kept.
        </Notice>
      )}
      {problem && <ErrorState problem={problem} compact />}
      <div>
        <Button
          variant={report.status === 'valid' ? 'secondary' : 'primary'}
          busy={busy}
          blockedReason={report.labelled > 0 ? null : 'Label some answers first.'}
          onClick={() => void start()}
        >
          Compare the judge with the labels
        </Button>
      </div>
    </div>
  );
}
