/** Six short questions about things that the app cannot find out by itself. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { Card, Form, Load, RadioField, useForm, useRequest } from '@nexgile/ui';
import { engine } from '../../../app/engine';
import type { Line } from '../WithLine';
import { type Answers, QUESTIONS, type Question } from './words';

type Hint = Schemas['FitHint'];
type Values = Record<keyof Answers, string>;

export function Questions(props: { line: Line; isFirst: boolean; onDecided: () => void }) {
  const { line, isFirst, onDecided } = props;
  const questions = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/fit/verdicts/questions', {
          params: { query: { line_id: line.id } },
          signal,
        }),
      ),
    [line.id],
  );
  if (line.is_archived) return null;
  return (
    <Card title={isFirst ? 'Six questions about the task' : 'Check again'}>
      <p>
        The app reads the rest by itself: the test of the cheaper options, the estimate, the
        examples, the test set and the owner. “I do not know” is a good answer. It leads to “not
        yet”, and never to a guess.
      </p>
      <Load state={questions} loadingLabel="Loading the questions">
        {(found) => (
          <Asked line={line} answers={found.answers} hints={found.hints} onDecided={onDecided} />
        )}
      </Load>
    </Card>
  );
}

function Asked(props: { line: Line; answers: Answers; hints: Hint[]; onDecided: () => void }) {
  const { line, answers, hints, onDecided } = props;
  const form = useForm<Values>({
    initial: answers,
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/fit/verdicts', {
          body: { line_id: line.id, answers: values as Answers },
        }),
      );
      onDecided();
    },
  });
  return (
    <Form form={form} submitLabel="Decide">
      <div className="fit-choices">
        {QUESTIONS.map((it) => (
          <RadioField
            key={it.name}
            label={it.label}
            hint={<Hints question={it} hints={hints} />}
            options={it.options}
            {...form.field(it.name)}
          />
        ))}
      </div>
    </Form>
  );
}

function Hints({ question, hints }: { question: Question; hints: Hint[] }) {
  const fromData = hints.filter((it) => it.about === question.name);
  const label = (value: string) => question.options.find((it) => it.value === value)?.label;
  return (
    <>
      {question.hint}
      {fromData.map((it) => (
        <span key={it.text} className="fit-hint">
          From your data: {it.text}
          {it.suggests && ` That suggests “${label(it.suggests) ?? it.suggests}”.`}
        </span>
      ))}
    </>
  );
}
