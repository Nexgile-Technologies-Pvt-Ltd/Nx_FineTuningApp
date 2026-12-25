/** How many servers answer for a live model, whether that is enough, and the limits (SRV-6). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  Dialog,
  Form,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { engine } from '../../app/engine';
import { type Copies, isOverLimit } from './words';

const LOOK_MS = 5000;
const MOST = 16;

const seconds = (ms: number) =>
  `${formatNumber(Math.max(0.1, ms / 1000), { maximumFractionDigits: 1 })} s`;

export function CopiesCard({ lineId }: { lineId: string }) {
  const [changing, setChanging] = useState(false);
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/serving/lines/{line_id}/scaling', {
          params: { path: { line_id: lineId } },
          signal,
        }),
      ),
    [lineId],
  );
  const { reload } = found;
  useEffect(() => {
    const timer = setInterval(reload, LOOK_MS);
    return () => clearInterval(timer);
  }, [reload]);

  return (
    <Card
      title="Servers of this model"
      actions={
        found.status === 'ready' && (
          <Button onClick={() => setChanging(true)}>Change the number of servers</Button>
        )
      }
    >
      <Load state={found} loadingLabel="Looking for the servers">
        {(copies) => (
          <>
            <Now copies={copies} />
            {changing && (
              <Change copies={copies} onClose={() => setChanging(false)} onChanged={reload} />
            )}
          </>
        )}
      </Load>
    </Card>
  );
}

function Now({ copies }: { copies: Copies }) {
  const { limits, blocked, servers } = copies;
  return (
    <>
      <p>{ruleOf(copies)}</p>
      {blocked && (
        <Notice tone="warn" title={`This model needs one more server. ${blocked.reason}`}>
          {blocked.next_step}{' '}
          {limits.limit_ms
            ? 'Until then, questions that wait too long go to the next model of the routing rule.'
            : 'Until then, questions wait for a free place. With a limit for the first word, they would go to the next model of the routing rule instead.'}
        </Notice>
      )}
      {copies.is_live && (
        <KeyValueList
          items={[
            {
              label: 'Servers now',
              value: servers.length ? servers.map(nameOf).join(', ') : 'None yet',
            },
            {
              label: 'Questions now',
              value: `${formatNumber(copies.running)} of ${plural(copies.places, 'place', 'places')} in use, ${formatNumber(copies.waiting)} waiting`,
            },
            {
              label: 'First word in the last minute',
              value:
                copies.p95_ms == null
                  ? 'No questions'
                  : `95 of 100 questions within ${seconds(copies.p95_ms)}${
                      limits.limit_ms
                        ? `, ${isOverLimit(copies) ? 'over' : 'inside'} the limit of ${seconds(limits.limit_ms)}`
                        : ''
                    } (${plural(copies.answers, 'question', 'questions')})`,
            },
          ]}
        />
      )}
    </>
  );
}

function nameOf(server: Copies['servers'][number]): string {
  return `${server.gpu ?? 'On the processor'} (${server.is_ready ? 'answers' : 'is loading'})`;
}

/** What the app does by itself, in one or two sentences. */
function ruleOf({ limits: { least, most, limit_ms: limit }, gpus, is_live }: Copies): string {
  if (most === 1) {
    return `One server answers${is_live ? '' : ' as soon as a version is live'}. The app does not add another one by itself.`;
  }
  const wish = limit ? `, so that the first word comes within ${seconds(limit)}` : '';
  const rule =
    least === most
      ? `${formatNumber(most)} servers answer, each on a GPU of its own.`
      : `The app keeps between ${formatNumber(least)} and ${formatNumber(most)} servers, each on a GPU of its own${wish}.`;
  if (gpus === 0) return `${rule} This computer has no GPU for them, so it stays at one.`;
  if (gpus != null && gpus < most) {
    return `${rule} This computer has ${plural(gpus, 'GPU', 'GPUs')}, so it cannot reach that number.`;
  }
  return rule;
}

function Change(props: { copies: Copies; onClose: () => void; onChanged: () => void }) {
  const { copies, onClose, onChanged } = props;
  const { least, most, limit_ms: limit } = copies.limits;
  const form = useForm({
    initial: { least: `${least}`, most: `${most}`, limit: limit ? `${limit / 1000}` : '' },
    validate: (values) => {
      const [low, high] = [count(values.least), count(values.most)];
      const time = parseNumber(values.limit);
      return {
        least: low === null ? `Enter a whole number from 1 to ${MOST}.` : null,
        most:
          high === null
            ? `Enter a whole number from 1 to ${MOST}.`
            : low !== null && high < low
              ? 'This is less than the smallest number of servers.'
              : null,
        limit:
          !values.limit.trim() || (time !== null && time >= 0.1 && time <= 600)
            ? null
            : 'Enter a number of seconds from 0.1 to 600, or leave it empty.',
      };
    },
    onSubmit: async (values) => {
      const time = parseNumber(values.limit);
      await unwrap(
        engine.PUT('/api/v1/serving/lines/{line_id}/scaling', {
          params: { path: { line_id: copies.line_id } },
          body: {
            least: Number(values.least),
            most: Number(values.most),
            limit_ms: time === null ? null : Math.round(time * 1000),
          },
        }),
      );
      announce('The number of servers is saved.');
      onChanged();
      onClose();
    },
  });
  return (
    <Dialog open title="Change the number of servers" onClose={onClose}>
      <Form form={form} submitLabel="Save" onCancel={onClose}>
        <p>
          The app adds a server when questions wait or answers get slow, and ends it when it was
          quiet for ten minutes. Each server needs a free GPU of its own and room in the budget. A
          model that is live always keeps one.
        </p>
        <NumberField label="Fewest servers" {...form.field('least')} />
        <NumberField label="Most servers" {...form.field('most')} />
        <NumberField
          label="Longest time to the first word"
          unit="seconds"
          optional
          hint="95 of 100 questions should have it by then. A question that waits longer for a free place goes to the next model of the routing rule."
          {...form.field('limit')}
        />
      </Form>
    </Dialog>
  );
}

function count(text: string): number | null {
  const found = parseNumber(text);
  return found !== null && Number.isInteger(found) && found >= 1 && found <= MOST ? found : null;
}
