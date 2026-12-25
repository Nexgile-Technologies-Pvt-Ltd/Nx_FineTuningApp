/** The first screen: is this worth the money, and what needs attention? (WS-3) */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  Dialog,
  EmptyState,
  formatCompact,
  formatDate,
  formatNumber,
  IconButton,
  Load,
  MenuButton,
  NO_VALUE,
  Notice,
  PageHeader,
  SelectField,
  SidePanel,
  Toolbar,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { Chart } from '@nexgile/ui/charts';
import { type ReactNode, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useFirstOpenPath } from '../../app/open-paths';
import { useOpenProject } from '../../app/projects';
import { useRights } from '../../app/rights';
import { saveFile } from '../../app/save-file';
import { FirstSteps } from './guide/Practise';
import { requestsWords, savingsChart } from './home-chart';
import {
  type HomeValue,
  isEmpty,
  micros,
  money,
  paidWords,
  PERIODS,
  type PeriodKind,
  periodWords,
  rate,
  rateWords,
  timeZone,
  tokensOf,
  withoutSign,
} from './home-words';
import { HomeLines } from './HomeLines';
import { type Figure, FIGURES, RowsBehind, RowsOfStep, shareWords } from './HomeRows';
import { BaselinePicker, currenciesOf, RatesForm } from './HomeSettings';
import './projects.css';

const isKind = (text: string | null): text is PeriodKind =>
  PERIODS.some((one) => one.value === text);

export function HomeScreen({ projectId }: ScreenProps) {
  const [params, setParams] = useSearchParams();
  const { projects } = useOpenProject();
  const period = params.get('period');
  const everything = params.get('all') === '1';
  const query = useMemo(
    () => ({
      period: isKind(period) ? period : ('month' as const),
      time_zone: timeZone(),
      include_tests: params.get('tests') === '1',
      ...(params.get('day') ? { day: params.get('day') ?? '' } : {}),
      ...(projectId && !everything ? { project_id: projectId } : {}),
    }),
    [params, period, projectId, everything],
  );
  const value = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/projects/home/value', { params: { query }, signal })),
    [query],
  );
  const change = (next: Record<string, string | null>) =>
    setParams(
      (old) => {
        const now = new URLSearchParams(old);
        for (const [name, text] of Object.entries(next)) {
          if (text === null) now.delete(name);
          else now.set(name, text);
        }
        return now;
      },
      { replace: true },
    );
  const known = projects?.status === 'ready' ? projects.data : [];
  const name = known.find((one) => one.id === projectId)?.name;
  const ready = value.status === 'ready' ? value.data : null;

  return (
    <div className="nx-stack">
      <PageHeader title="Home" actions={ready && <ExportMenu value={ready} query={query} />}>
        Is it worth the money, and what needs attention?
      </PageHeader>
      <FirstSteps />
      <Toolbar label="What the figures cover">
        <SelectField<PeriodKind>
          label="Period"
          value={query.period}
          options={PERIODS}
          onChange={(kind) => change({ period: kind })}
        />
        <SelectField
          label="Projects"
          value={everything || !projectId ? 'all' : 'open'}
          options={[
            ...(projectId ? [{ value: 'open', label: name ?? 'The open project' }] : []),
            { value: 'all', label: 'All projects' },
          ]}
          onChange={(scope) => change({ all: scope === 'all' ? '1' : null })}
        />
        <CheckboxField
          label="Include tests"
          checked={query.include_tests}
          onChange={(on) => change({ tests: on ? '1' : null })}
        />
      </Toolbar>
      <Load state={value} loadingLabel="Adding up the period">
        {(found) => (
          <Period
            value={found}
            query={query}
            onDay={(day) => change({ day })}
            onChanged={value.reload}
          />
        )}
      </Load>
      <h2>Model lines</h2>
      <HomeLines projectId={everything ? null : (projectId ?? null)} value={ready} />
    </div>
  );
}

type Query = Readonly<{
  period: PeriodKind;
  time_zone: string;
  include_tests: boolean;
  day?: string;
  project_id?: string;
}>;

const asText = (query: Query): Record<string, string> =>
  Object.fromEntries(Object.entries(query).map(([name, one]) => [name, String(one)]));

function ExportMenu({ value, query }: { value: HomeValue; query: Query }) {
  const [problem, setProblem] = useState<string | null>(null);
  async function save() {
    setProblem(null);
    try {
      const file = await unwrap(
        engine.GET('/api/v1/projects/home/value.csv', { params: { query }, parseAs: 'text' }),
      );
      const { kind, first_day } = value.period;
      await saveFile(`${kind}-${first_day}.csv`, new Blob([String(file)], { type: 'text/csv' }));
    } catch (error) {
      const refused = toProblem(error);
      setProblem(`${refused.detail} ${refused.next_step}`);
    }
  }
  return (
    <>
      {problem && (
        <Notice tone="bad" title="The file was not saved">
          {problem}
        </Notice>
      )}
      <MenuButton
        label="Export"
        icon="download"
        items={[{ label: 'All rows as a table (CSV)', onSelect: () => void save() }]}
      />
    </>
  );
}

function Period(props: {
  value: HomeValue;
  query: Query;
  onDay: (day: string) => void;
  onChanged: () => void;
}) {
  const { value, query, onDay, onChanged } = props;
  const { period, total } = value;
  const [opened, setOpened] = useState<Figure | null>(null);
  const [asking, setAsking] = useState<'baseline' | 'rates' | null>(null);
  const behind = useMemo(() => {
    const text = asText(query);
    return (step: string) => <RowsOfStep step={step} query={text} />;
  }, [query]);
  const chart = useMemo(() => savingsChart(behind), [behind]);
  const saved = () => {
    setAsking(null);
    onChanged();
  };
  const mayChoose = useRights()('manage', null);
  const isLoss = micros(total.saving) < 0;
  const several = currenciesOf(value).length > 1 || value.settings.currency;
  return (
    <>
      <div className="projects-period">
        <IconButton
          icon="chevronLeft"
          label={`The ${period.kind} before`}
          onClick={() => onDay(period.day_before)}
        />
        <h2>{periodWords(period)}</h2>
        <IconButton
          icon="chevronRight"
          label={`The next ${period.kind}`}
          aria-disabled={!period.day_after}
          onClick={() => period.day_after && onDay(period.day_after)}
        />
        <span className="nx-hint">
          {period.is_running ? 'Not over yet. ' : ''}Time zone: {period.time_zone}
        </span>
      </div>
      {value.is_sample_data && (
        <Notice tone="warn" title="Sample data">
          The requests and costs below are made up. They are not results.
        </Notice>
      )}
      {value.no_traffic_because && (
        <Notice tone="info" title="Nothing counts the requests yet">
          {value.no_traffic_because}
        </Notice>
      )}
      <ul className="projects-figures">
        <FigureButton
          figure="tokens"
          number={total.requests > 0 ? formatCompact(tokensOf(total)) : NO_VALUE}
          onOpen={setOpened}
        >
          {total.requests > 0 &&
            `${formatCompact(Number(total.input_tokens))} in, ${formatCompact(Number(total.output_tokens))} out, ${requestsWords(total.requests)}`}
        </FigureButton>
        <FigureButton
          figure="cost"
          number={
            value.paid_in_one && total.paid.length > 0 ? money(value.paid_in_one) : paidWords(total)
          }
          onOpen={setOpened}
        >
          {[
            value.paid_in_one && total.paid.length > 1 && `${paidWords(total)}, with your rates.`,
            total.requests_without_price > 0 &&
              `${requestsWords(total.requests_without_price)} without a price are missing.`,
          ]
            .filter(Boolean)
            .join(' ')}
        </FigureButton>
        <FigureButton figure="tuned" number={shareWords(value)} onOpen={setOpened}>
          {value.routed_requests > 0 &&
            `${formatNumber(value.tuned_requests)} of ${requestsWords(value.routed_requests)}`}
        </FigureButton>
        <FigureButton
          figure="saving"
          label={isLoss ? 'Loss' : FIGURES.saving}
          number={isLoss && total.saving ? withoutSign(total.saving) : money(total.saving)}
          onOpen={setOpened}
        >
          {isLoss && 'The baseline would have been cheaper. '}
          {total.saving && `${requestsWords(total.compared)} compared`}
        </FigureButton>
      </ul>
      <Card
        title="Baseline"
        actions={
          mayChoose && (
            <>
              {several && <Button onClick={() => setAsking('rates')}>Currency and rates</Button>}
              <Button
                variant={value.settings.baseline ? 'secondary' : 'primary'}
                onClick={() => setAsking('baseline')}
              >
                {value.settings.baseline ? 'Change the baseline' : 'Choose a baseline'}
              </Button>
            </>
          )
        }
      >
        <BaselineWords value={value} />
      </Card>
      {total.saving && <Chart chart={chart} data={value} />}
      <Missing value={value} />
      <SidePanel
        open={opened !== null}
        title={opened ? FIGURES[opened] : ''}
        size="large"
        onClose={() => setOpened(null)}
      >
        {opened && <RowsBehind figure={opened} value={value} />}
      </SidePanel>
      <Dialog
        open={asking === 'baseline'}
        title="What do you compare with?"
        size="large"
        onClose={() => setAsking(null)}
      >
        <BaselinePicker
          settings={value.settings}
          onSaved={saved}
          onCancel={() => setAsking(null)}
        />
      </Dialog>
      <Dialog open={asking === 'rates'} title="Currency and rates" onClose={() => setAsking(null)}>
        <RatesForm value={value} onSaved={saved} onCancel={() => setAsking(null)} />
      </Dialog>
    </>
  );
}

function FigureButton(props: {
  figure: Figure;
  label?: string;
  number: string;
  onOpen: (figure: Figure) => void;
  children?: ReactNode;
}) {
  const { figure, label = FIGURES[figure], number, onOpen, children } = props;
  return (
    <li>
      <button
        type="button"
        className="projects-figure"
        aria-haspopup="dialog"
        onClick={() => onOpen(figure)}
      >
        <span>{label}</span>
        <strong>{number}</strong>
        <span className="nx-hint">{children}</span>
        <span className="projects-open">Show the rows</span>
      </button>
    </li>
  );
}

/** The model, its price and the date: a saving is never against a vague "before". */
function BaselineWords({ value }: { value: HomeValue }) {
  const { baseline } = value.settings;
  if (!baseline) {
    return (
      <p>
        No baseline is chosen, so there is no saving to show. Choose the model that would answer if
        you did not have your own.
      </p>
    );
  }
  return (
    <>
      <p>
        <strong>
          <bdi>{baseline.model}</bdi>
        </strong>
        . Way of buying: <code>{baseline.path}</code>
      </p>
      <ul className="projects-prices">
        {value.prices.map((price) => (
          <li key={price.used_from}>
            {price.price_id ? (
              <>
                {rate(price.input)} for 1M input tokens and {rate(price.output)} for 1M output
                tokens. Price from {formatDate(price.starts_on)}, read on{' '}
                {formatDate(price.read_on)}.
              </>
            ) : (
              price.problem
            )}
          </li>
        ))}
      </ul>
      {rateWords(value.settings).map((words) => (
        <p key={words} className="nx-hint">
          {words}
        </p>
      ))}
    </>
  );
}

/** What the figures leave out. It is always there, because a figure without it says too much. */
function Missing({ value }: { value: HomeValue }) {
  const firstOpen = useFirstOpenPath();
  const router = firstOpen('/router');
  const costs = firstOpen('/cost');
  if (isEmpty(value.total)) {
    return (
      <EmptyState title="No data in this period">
        No agent sent a request in these days. Choose another period
        {router ? (
          <>
            , or <Link to={router}>see how agents reach the models</Link>
          </>
        ) : null}
        .
      </EmptyState>
    );
  }
  return (
    <Card title="What these figures leave out">
      <ul className="projects-missing">
        {value.notes.map((note) => (
          <li key={note.code + note.text}>
            {note.text} {note.next_step}
          </li>
        ))}
        {!value.includes_tests && <li>Requests that were only a test are not counted.</li>}
        <li>
          The cost of training is not in the savings.
          {costs && (
            <>
              {' '}
              <Link to={costs}>The costs</Link> show it.
            </>
          )}
        </li>
      </ul>
    </Card>
  );
}
