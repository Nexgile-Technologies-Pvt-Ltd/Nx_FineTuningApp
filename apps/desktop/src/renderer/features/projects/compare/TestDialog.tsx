/** Starts the test that a build is missing, with the same cases as the other builds. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { Dialog, EmptyState, Form, Load, SelectField, useForm, useRequest } from '@nexgile/ui';
import { useRef } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { type BuildColumn, type TestUsed, testWords } from './data';

type Settings = Schemas['AnswerSettings'];

interface Props {
  lineId: string;
  build: BuildColumn;
  /** The test of the other builds. Null when this is the first one. */
  test: TestUsed | null;
  /** A finished run of that test. Its settings are used again. */
  likeRunId: string | null;
  onStarted: () => void;
  onClose: () => void;
}

export function TestDialog(props: Props) {
  const { lineId, build, test, likeRunId, onClose } = props;
  const found = useRequest(
    async (signal) => {
      const [sets, like] = await Promise.all([
        test
          ? null
          : unwrap(
              engine.GET('/api/v1/evaluation/test-sets', {
                params: { query: { line_id: lineId } },
                signal,
              }),
            ),
        likeRunId
          ? unwrap(
              engine.GET('/api/v1/evaluation/runs/{run_id}', {
                params: { path: { run_id: likeRunId } },
                signal,
              }),
            )
          : null,
      ]);
      const usable = (sets?.items ?? [])
        .map((entry) => entry.test_set)
        .filter((set) => (set.kind ?? 'quality') === 'quality');
      return {
        tests: test
          ? [test]
          : usable.map(
              (set): TestUsed => ({
                id: set.id,
                name: set.name,
                version: set.version,
                included_blind: false,
              }),
            ),
        settings: like?.run.subject.settings ?? null,
      };
    },
    [lineId, test, likeRunId],
  );
  return (
    <Dialog open title={`Test ${build.name} in ${build.bits} bits`} onClose={onClose}>
      <Load state={found} loadingLabel="Looking for the test">
        {({ tests, settings }) =>
          tests.length === 0 ? (
            <EmptyState
              title="This model line has no test set yet"
              action={<Link to="/evaluation">Make a test set</Link>}
            >
              All builds have to answer the same cases, so a test set comes first.
            </EmptyState>
          ) : (
            <TestForm {...props} tests={tests} settings={settings} />
          )
        }
      </Load>
    </Dialog>
  );
}

function TestForm(props: Props & { tests: readonly TestUsed[]; settings: Settings | null }) {
  const { build, test, tests, settings, onStarted, onClose } = props;
  // A second press after a lost answer has to find the same run.
  const key = useRef(crypto.randomUUID());
  const form = useForm<{ test: string }>({
    initial: { test: tests[0]?.id ?? '' },
    onSubmit: async (values) => {
      const chosen = tests.find((one) => one.id === values.test);
      if (!chosen) return;
      await unwrap(
        engine.POST('/api/v1/evaluation/runs', {
          body: {
            test_set_id: chosen.id,
            test_set_version: chosen.version,
            subject: {
              version_id: build.version_id,
              temperature: settings?.temperature ?? 0,
              max_output_tokens: settings?.max_output_tokens ?? 1024,
              seed: settings ? (settings.seed ?? null) : 0,
              repeats: settings?.repeats ?? 1,
            },
            include_blind: chosen.included_blind,
            idempotency_key: key.current,
          },
        }),
      );
      onStarted();
    },
  });
  return (
    <Form form={form} submitLabel="Run test" onCancel={onClose}>
      {test ? (
        <p>
          {build.name} answers the same cases as the other builds:{' '}
          <span dir="auto">{testWords(test)}</span>. The test works in the background.
        </p>
      ) : (
        <SelectField
          label="Test set"
          hint="Test the other builds with the same one. Other cases cannot be compared."
          options={tests.map((one) => ({ value: one.id, label: testWords(one) }))}
          {...form.field('test')}
        />
      )}
      {test?.included_blind && (
        <p>
          The other builds also answered the blind part, so this uses up one more of the few runs
          that may do so.
        </p>
      )}
    </Form>
  );
}
