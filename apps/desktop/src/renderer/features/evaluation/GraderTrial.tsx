/** Try graders on sample answers. Nothing is stored. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ErrorState,
  type Problem,
  TextAreaField,
  TextField,
  toProblem,
} from '@nexgile/ui';
import { type FormEvent, useState } from 'react';
import { engine } from '../../app/engine';
import type { CombinedGrade, GraderBody, GraderRule } from './data';
import { GradeResult } from './GradeResult';

interface Sample {
  key: number;
  question: string;
  answer: string;
  reference: string;
  passage: string;
}

export interface GraderTrialProps {
  graders: readonly GraderBody[];
  rule: GraderRule;
  /** An own grader belongs to a project, so it needs the model line. */
  lineId: string | null;
  nameOf: (id: string) => string;
}

const EMPTY = { question: '', answer: '', reference: '', passage: '' };

export function GraderTrial({ graders, rule, lineId, nameOf }: GraderTrialProps) {
  const [samples, setSamples] = useState<Sample[]>([{ key: 0, ...EMPTY }]);
  const [results, setResults] = useState<readonly CombinedGrade[]>([]);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);

  function change(key: number, part: Partial<Sample>) {
    setSamples((old) => old.map((entry) => (entry.key === key ? { ...entry, ...part } : entry)));
    setResults([]);
  }

  async function run(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setProblem(null);
    try {
      const answer = await unwrap(
        engine.POST('/api/v1/evaluation/graders/try', {
          body: {
            graders: [...graders],
            grader_rule: rule,
            line_id: lineId,
            answers: samples.map((sample) => ({
              question: sample.question,
              answer: sample.answer,
              reference: sample.reference || null,
              passages: sample.passage ? [{ text: sample.passage, document_name: '' }] : [],
            })),
          },
        }),
      );
      setResults(answer.items);
    } catch (error) {
      setResults([]);
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="nx-stack" onSubmit={(event) => void run(event)}>
      {samples.map((sample, index) => (
        <Card key={sample.key} title={`Sample answer ${index + 1}`}>
          <TextAreaField
            label="Answer of the model"
            rows={2}
            value={sample.answer}
            onChange={(answer) => change(sample.key, { answer })}
          />
          <TextField
            label="Right answer"
            optional
            value={sample.reference}
            onChange={(reference) => change(sample.key, { reference })}
          />
          <TextField
            label="Question"
            optional
            value={sample.question}
            onChange={(question) => change(sample.key, { question })}
          />
          <TextAreaField
            label="Source passage"
            optional
            rows={2}
            hint="The grader for citations, a model as judge and your own graders can use it."
            value={sample.passage}
            onChange={(passage) => change(sample.key, { passage })}
          />
          <div aria-live="polite">
            {results[index] && <GradeResult grade={results[index]} nameOf={nameOf} />}
          </div>
        </Card>
      ))}
      {problem && <ErrorState problem={problem} compact />}
      <div className="nx-row">
        <Button
          icon="add"
          blockedReason={samples.length < 50 ? null : 'Fifty answers fit in one try.'}
          onClick={() =>
            setSamples((old) => [...old, { key: (old.at(-1)?.key ?? 0) + 1, ...EMPTY }])
          }
        >
          Add an answer
        </Button>
        <Button type="submit" variant="primary" busy={busy}>
          Grade the answers
        </Button>
      </div>
    </form>
  );
}
