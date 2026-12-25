/** What each way to an answer costs for one task, and the hours of own GPUs (RTR-8). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  DataTable,
  EmptyState,
  Load,
  Notice,
  NumberField,
  parseNumber,
  SelectField,
  StatusLabel,
  TextField,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { OwnGpusCard } from './OwnGpusCard';
import {
  assumptionWords,
  type Comparison,
  money,
  type Path,
  rateWords,
  regionWords,
  sinceWords,
  sizeWords,
  howBusy,
  wayWords,
} from './prices';
import { projectOf, RouterFrame } from './RouterFrame';

interface Size {
  input: string;
  cached: string;
  output: string;
}

export function PricesScreen(props: ScreenProps) {
  const [version, setVersion] = useState(0);
  const [task, setTask] = useState('');
  const [day, setDay] = useState('');
  /** null: the usual size, as the engine measured it. */
  const [size, setSize] = useState<Size | null>(null);
  const wrong = size && wrongSize(size);
  const query = {
    ...(task ? { task } : {}),
    ...(/^\d{4}-\d{2}-\d{2}$/.test(day) ? { on: day } : {}),
    ...(size && !wrong
      ? {
          input_tokens: Number(parseNumber(size.input)),
          cached_input_tokens: Number(parseNumber(size.cached)),
          output_tokens: Number(parseNumber(size.output)),
        }
      : {}),
  };
  const comparison = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/prices', { params: { query }, signal })),
    [version, JSON.stringify(query)],
  );
  const found = comparison.status === 'ready' ? comparison.data : null;
  const shown = size ?? (found ? asText(found) : { input: '', cached: '', output: '' });
  const change = (part: Partial<Size>) => setSize({ ...shown, ...part });

  return (
    <RouterFrame active="/router/prices" projectId={projectOf(props)}>
      <Card title="What each way to an answer costs">
        <div className="nx-stack">
          <Toolbar label="What to compare">
            <SelectField
              label="Task"
              value={task}
              options={[
                { value: '', label: 'Every request' },
                ...(found?.tasks ?? (task ? [task] : [])).map((name) => ({
                  value: name,
                  label: name,
                })),
              ]}
              onChange={(name) => {
                setTask(name);
                setSize(null);
              }}
            />
            <TextField
              label="Prices of this day"
              type="date"
              value={day || (found?.on ?? '')}
              onChange={setDay}
            />
            <NumberField
              label="Tokens in a request"
              value={shown.input}
              onChange={(input) => change({ input })}
            />
            <NumberField
              label="Of these, cached"
              value={shown.cached}
              onChange={(cached) => change({ cached })}
            />
            <NumberField
              label="Tokens in an answer"
              value={shown.output}
              onChange={(output) => change({ output })}
            />
            {size && <Button onClick={() => setSize(null)}>Use the usual size</Button>}
          </Toolbar>
          {wrong ? (
            <Notice tone="bad" title={wrong} />
          ) : (
            found && <p className="nx-hint">Size of a request: {sizeWords(found.size)}</p>
          )}
          <Load
            state={comparison}
            loadingLabel="Loading the prices"
            isEmpty={(data) => data.paths.length === 0}
            whenEmpty={
              <EmptyState title="No model yet">
                Add the models that your agents use, each with its way of buying. Then their prices
                stand here side by side.
              </EmptyState>
            }
          >
            {(data) => <Paths comparison={data} />}
          </Load>
        </div>
      </Card>
      <OwnGpusCard onChanged={() => setVersion((old) => old + 1)} />
    </RouterFrame>
  );
}

function Paths({ comparison }: { comparison: Comparison }) {
  return (
    <div className="nx-stack">
      {comparison.currencies.length > 1 && (
        <Notice tone="info" title={`These prices are in ${comparison.currencies.join(' and ')}.`}>
          The app never converts a currency, so it does not say which way is the cheapest. The
          router then follows the order in the rule.
        </Notice>
      )}
      <DataTable
        label="Ways to an answer"
        layout="fit"
        rows={comparison.paths}
        rowId={(path) => `${path.target_id} ${path.name} ${path.path}`}
        columns={[
          {
            id: 'name',
            header: 'Model',
            grow: 2,
            cell: (path) => (
              <>
                {path.name}
                {path.model_id && path.model_id !== path.name && (
                  <p className="nx-hint">{path.model_id}</p>
                )}
                {path.is_cheapest && (
                  <p>
                    <StatusLabel tone="good">Lowest price</StatusLabel>
                  </p>
                )}
              </>
            ),
          },
          {
            id: 'way',
            header: 'Way of buying',
            grow: 2,
            cell: (path) => (
              <>
                {wayWords(path)}
                <p className="nx-hint">{regionWords(path)}</p>
              </>
            ),
          },
          {
            id: 'rate',
            header: 'Price for 1M tokens',
            grow: 3,
            cell: (path) => <Rate path={path} />,
          },
          {
            id: 'blended',
            header: 'At this size, for 1M',
            cell: (path) => money(path.per_million),
          },
          { id: 'cost', header: 'For 1,000 requests', cell: (path) => money(path.cost) },
          {
            id: 'state',
            header: comparison.task ? 'May get this task' : 'Can answer',
            grow: 2,
            cell: (path) => <CanAnswer path={path} />,
          },
        ]}
      />
      <p className="nx-hint">
        A rule that takes the cheapest model uses these prices, by the time at which a request
        arrives. Limits such as the region and passed tests always come first. Between equal prices,
        the order in the rule decides.
      </p>
    </div>
  );
}

function Rate({ path }: { path: Path }) {
  if (path.problem) {
    return (
      <>
        <StatusLabel tone="warn">No price</StatusLabel>
        <p className="nx-hint">
          {path.problem} {path.next_step} Until then, the router never takes it because of its
          price.
        </p>
      </>
    );
  }
  const use = path.own_gpu && howBusy(path.own_gpu);
  return (
    <>
      {rateWords(path)}
      {path.own_gpu ? (
        <p className="nx-hint">{assumptionWords(path.own_gpu)}</p>
      ) : (
        <p className="nx-hint">
          {path.is_free
            ? 'Enter the hours of its GPU below to compare it fairly.'
            : sinceWords(path)}
        </p>
      )}
      {use && <StatusLabel tone={use.tone}>{use.words}</StatusLabel>}
      {use?.why && <p className="nx-hint">{use.why}</p>}
      {path.needs_check && (
        <p>
          <StatusLabel tone="warn">Check this price</StatusLabel>{' '}
          <Link to="/pricing">Open the price book</Link>
        </p>
      )}
    </>
  );
}

function CanAnswer({ path }: { path: Path }) {
  if (path.target_id === null) {
    return (
      <>
        <StatusLabel tone="quiet">No service yet</StatusLabel>
        <p className="nx-hint">
          The price book knows this way. <Link to="/router/models">Add the model</Link> to use it.
        </p>
      </>
    );
  }
  if (path.not_allowed) {
    return (
      <>
        <StatusLabel tone="bad">No</StatusLabel>
        <p className="nx-hint">{path.not_allowed}</p>
      </>
    );
  }
  return <StatusLabel tone="good">Yes</StatusLabel>;
}

function asText({ size }: Comparison): Size {
  return {
    input: String(size.input_tokens),
    cached: String(size.cached_input_tokens),
    output: String(size.output_tokens),
  };
}

function wrongSize(size: Size): string | null {
  const [input, cached, output] = [size.input, size.cached, size.output].map(parseNumber);
  for (const value of [input, cached, output]) {
    if (value === null || value === undefined || !Number.isInteger(value) || value < 0) {
      return 'Enter whole numbers of tokens, 0 or more.';
    }
  }
  if (Number(input) + Number(output) === 0) return 'A request without any tokens has no price.';
  if (Number(cached) > Number(input)) return 'The cached tokens are a part of the request.';
  return null;
}
