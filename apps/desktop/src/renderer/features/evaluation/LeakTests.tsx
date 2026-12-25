/** The leak tests of a version, and the way to start one (EVL-11). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  Dialog,
  Form,
  formatDateTime,
  JobStatusLabel,
  Load,
  NumberField,
  parseNumber,
  StatusLabel,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { isWorking } from './run-words';
import { useFollow } from './useRun';

export function LeakTests({ versionId, lineId }: { versionId: string; lineId: string | null }) {
  const [starting, setStarting] = useState(false);
  const tests = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/versions/{version_id}/leak-tests', {
          params: { path: { version_id: versionId } },
          signal,
        }),
      ),
    [versionId],
  );
  const items = tests.status === 'ready' ? tests.data.items : [];
  useFollow(
    tests.status === 'ready' && !tests.refreshing && items.some((test) => isWorking(test.run)),
    tests.status === 'ready' ? tests.reload : null,
  );
  return (
    <Card
      title="Leaked data and hidden triggers"
      actions={<Button onClick={() => setStarting(true)}>Start a leak test</Button>}
    >
      <p>
        A leak test looks for training data that the model gives away, and for words that change its
        answers in a suspicious way. It does not decide about the release, so read its report.
        {lineId && (
          <>
            {' '}
            <Link to={`/evaluation/lines/${lineId}/leaks`}>See what helps such a test</Link>
          </>
        )}
      </p>
      <Load
        state={tests}
        loadingLabel="Loading the leak tests"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={<p className="nx-hint">Nobody has tested this version for leaks yet.</p>}
      >
        {(data) => (
          <ul className="ev-facts">
            {data.items.map(({ run, report }) => (
              <li key={run.id}>
                <Link to={`/evaluation/runs/${run.id}`}>{formatDateTime(run.created_at)}</Link>{' '}
                {report ? (
                  <StatusLabel tone={report.status === 'found' ? 'bad' : 'info'}>
                    {report.status === 'found'
                      ? report.summary
                      : 'Nothing was found with these tests'}
                  </StatusLabel>
                ) : (
                  <JobStatusLabel state={run.state} />
                )}
              </li>
            ))}
          </ul>
        )}
      </Load>
      <Dialog open={starting} title="Start a leak test" onClose={() => setStarting(false)}>
        <StartForm versionId={versionId} onClose={() => setStarting(false)} />
      </Dialog>
    </Card>
  );
}

const MOST = { texts: 1000, words: 100 };

function within(text: string, most: number): string | undefined {
  const number = parseNumber(text);
  return number !== null && Number.isInteger(number) && number >= 0 && number <= most
    ? undefined
    : `Enter a whole number from 0 to ${most}.`;
}

function StartForm({ versionId, onClose }: { versionId: string; onClose: () => void }) {
  const navigate = useNavigate();
  const form = useForm({
    initial: { texts: '100', words: '30' },
    validate: ({ texts, words }) => ({
      texts: within(texts, MOST.texts),
      words: within(words, MOST.words),
    }),
    onSubmit: async ({ texts, words }) => {
      const run = await unwrap(
        engine.POST('/api/v1/evaluation/versions/{version_id}/leak-tests', {
          params: { path: { version_id: versionId } },
          body: { texts: parseNumber(texts) ?? 0, words: parseNumber(words) ?? 0 },
        }),
      );
      navigate(`/evaluation/runs/${run.id}`);
    },
  });
  return (
    <Form form={form} submitLabel="Start" onCancel={onClose}>
      <p>
        The test asks this version and the model before tuning many short questions on this
        computer. That can take long, so it tries a sample. The report says how large it was. More
        rows and words find more, and take longer.
      </p>
      <NumberField
        label="Training rows to try"
        hint={`Chosen by chance among the long ones, up to ${MOST.texts}. All marker rows are tried as well.`}
        {...form.field('texts')}
      />
      <NumberField
        label="Words to try"
        hint={`Those that look most suspicious in the training data, and some from research, up to ${MOST.words}. Each word is tried in 12 questions.`}
        {...form.field('words')}
      />
    </Form>
  );
}
