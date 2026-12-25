/** The result of one answer: the decision, the reason, and what each grader said. */
import { StatusLabel, type Tone } from '@nexgile/ui';
import type { Schemas } from '@nexgile/api-client';
import type { CombinedGrade } from './data';

const STATUS: Record<Schemas['GradeStatus'], { tone: Tone; words: string }> = {
  passed: { tone: 'good', words: 'Passed' },
  failed: { tone: 'bad', words: 'Failed' },
  error: { tone: 'warn', words: 'Error, does not count as passed' },
  waiting: { tone: 'quiet', words: 'A person has to look, does not count as passed' },
  not_graded: { tone: 'warn', words: 'Not graded, does not count as passed' },
};

export function GradeStatus({ status }: { status: Schemas['GradeStatus'] }) {
  return <StatusLabel tone={STATUS[status].tone}>{STATUS[status].words}</StatusLabel>;
}

export interface GradeResultProps {
  grade: CombinedGrade;
  /** The name of a grader by its ID. */
  nameOf: (id: string) => string;
}

export function GradeResult({ grade, nameOf }: GradeResultProps) {
  const single = Object.entries(grade.grades);
  return (
    <div className="nx-stack">
      <p>
        <GradeStatus status={grade.status} />
      </p>
      <p dir="auto">{grade.reason}</p>
      {grade.disagree && <StatusLabel tone="warn">The graders disagree</StatusLabel>}
      {single.length > 1 && (
        <ul>
          {single.map(([id, one]) => (
            <li key={id} dir="auto">
              <strong>{nameOf(id)}:</strong> <GradeStatus status={one.status} /> {one.reason}
            </li>
          ))}
        </ul>
      )}
      {single.map(
        ([id, one]) =>
          one.suggestion && (
            <p key={id} className="nx-hint">
              {one.suggestion}
            </p>
          ),
      )}
    </div>
  );
}
