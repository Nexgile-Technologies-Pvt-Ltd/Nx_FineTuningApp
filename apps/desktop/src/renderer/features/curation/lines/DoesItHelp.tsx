import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { useOne } from '../useOne';
import {
  BASE,
  changeText,
  DIFFERENCES,
  isOpen,
  type Line,
  type Plan,
  rateText,
  SIDES,
  STATES,
  STEPS,
  type Trial,
  VERDICTS,
} from './words';

const LOOK_AGAIN_MS = 5000;

/** One training with the map against one without it. The switch follows the result. */
export function DoesItHelp({ line, onChanged }: { line: Line; onChanged: () => void }) {
  const state = useRequest(
    async (signal) => {
      const path = { params: { path: { line_id: line.line_id } }, signal };
      const [plan, trials] = await Promise.all([
        unwrap(engine.GET(`${BASE}/trial-plan`, path)),
        unwrap(engine.GET(`${BASE}/trials`, path)),
      ]);
      return { plan, trials };
    },
    [line.line_id],
  );
  const reload = state.status === 'ready' ? state.reload : null;
  const open = state.status === 'ready' && isOpen(state.data.trials[0]);
  useEffect(() => {
    if (!open || !reload) return undefined;
    const timer = setInterval(reload, LOOK_AGAIN_MS);
    return () => clearInterval(timer);
  }, [open, reload]);
  const changed = () => {
    reload?.();
    onChanged();
  };
  return (
    <Card title="Does the map help?">
      <p>
        The app trains two models from the same start, with the same settings and the same number of
        steps. One gets new pairs about the terms that have too few, the other gets as many pairs
        from all documents. Both answer the same test. The map is used for this line only when the
        first model is better by more than chance.
      </p>
      <Load state={state} loadingLabel="Loading the comparisons">
        {({ plan, trials }) => (
          <div className="nx-stack">
            <Switch line={line} last={trials[0]} onChanged={changed} />
            {trials[0] && <OneTrial line={line} trial={trials[0]} onChanged={changed} />}
            {!isOpen(trials[0]) && (
              <Start
                line={line}
                plan={plan}
                again={trials.length > 0}
                onStarted={() => reload?.()}
              />
            )}
            {trials.length > 1 && <Earlier trials={trials.slice(1)} />}
          </div>
        )}
      </Load>
    </Card>
  );
}

function Switch(props: { line: Line; last: Trial | undefined; onChanged: () => void }) {
  const { line, last, onChanged } = props;
  const { busy, problem, run } = useOne(onChanged);
  const mayTurnOn = last?.state === 'done' && ['helps', 'mixed'].includes(last.verdict ?? '');
  const turn = (on: boolean) =>
    run(
      'switch',
      () =>
        unwrap(
          engine.PUT(`${BASE}/switch`, {
            params: { path: { line_id: line.line_id } },
            body: { on },
          }),
        ),
      on ? 'The map is on for this model line.' : 'The map is off for this model line.',
    );
  return (
    <div className="cur-copy">
      <div className="cur-copy-head">
        <StatusLabel tone={line.uses_map ? 'good' : 'quiet'}>
          {line.uses_map ? 'The map is on for this line' : 'The map is off for this line'}
        </StatusLabel>
        {(line.uses_map || mayTurnOn) && (
          <Button size="small" busy={busy !== null} onClick={() => void turn(!line.uses_map)}>
            {line.uses_map ? 'Turn it off' : 'Turn it on'}
          </Button>
        )}
      </div>
      <p>{line.reason}</p>
      {problem && <ErrorState problem={problem} compact />}
      {line.uses_map && <WritePairs line={line} />}
    </div>
  );
}

function WritePairs({ line }: { line: Line }) {
  const [passages, setPassages] = useState('50');
  const [draft, setDraft] = useState<string | null>(null);
  const { busy, problem, run } = useOne(() => undefined);
  const wanted = parseNumber(passages);
  const good = isPassages(wanted);
  return (
    <>
      <div className="cur-put">
        <NumberField
          label="Passages about terms with few pairs"
          value={passages}
          onChange={setPassages}
          error={good ? null : 'Enter 1 to 5,000.'}
        />
        <Button
          busy={busy !== null}
          blockedReason={good ? null : 'Correct the number first.'}
          onClick={() =>
            void run(
              'pairs',
              async () => {
                const made = await unwrap(
                  engine.POST(`${BASE}/pairs`, {
                    params: { path: { line_id: line.line_id } },
                    body: { passages: wanted ?? 50 },
                  }),
                );
                setDraft(made.dataset_version_id);
              },
              'A model writes the pairs into a draft.',
            )
          }
        >
          Write pairs for them
        </Button>
      </div>
      {draft && (
        <Notice tone="good" title="A model writes the pairs into a draft.">
          <Link to={`/datasets/versions/${draft}`}>Open the draft</Link>
        </Notice>
      )}
      {problem && <ErrorState problem={problem} compact />}
    </>
  );
}

function Start(props: { line: Line; plan: Plan; again: boolean; onStarted: () => void }) {
  const { line, plan, again, onStarted } = props;
  const [passages, setPassages] = useState('50');
  const [fromMap, setFromMap] = useState(false);
  const { busy, problem, run } = useOne(onStarted);
  const wanted = parseNumber(passages);
  const good = isPassages(wanted);
  if (plan.problem) {
    return (
      <Notice tone="info" title={plan.problem}>
        {plan.next_step}
      </Notice>
    );
  }
  return (
    <section>
      <h3>{again ? 'Compare again' : 'Compare'}</h3>
      <KeyValueList
        items={[
          { label: 'Settings from', value: plan.run_name ?? '–' },
          {
            label: 'Both begin with',
            value: plan.dataset
              ? `${plan.dataset.name}, version ${formatNumber(plan.dataset.number)}`
              : '–',
          },
          {
            label: 'Test',
            value: `${plan.test_set_name ?? '–'}, ${plural(plan.test_cases, 'open case', 'open cases')}`,
          },
          { label: 'Terms with few pairs', value: formatNumber(plan.thin_terms) },
        ]}
      />
      <NumberField
        label="Passages for new pairs, for each of the two models"
        value={passages}
        onChange={setPassages}
        error={good ? null : 'Enter 1 to 5,000.'}
        hint="A side can get fewer pairs than the other when the check removes some. The result says so."
      />
      <CheckboxField
        label="The test set was made with the help of this map"
        hint="Then the test favours the map, and the result says so."
        checked={fromMap}
        onChange={setFromMap}
      />
      <Notice tone="info" title="This runs two whole trainings and two tests.">
        It takes about twice as long as the training that the settings come from, and the model that
        writes the pairs may cost money.
      </Notice>
      {problem && <ErrorState problem={problem} compact />}
      <div className="cur-put">
        <Button
          variant="primary"
          busy={busy !== null}
          blockedReason={good ? null : 'Correct the number first.'}
          onClick={() =>
            void run(
              'start',
              () =>
                unwrap(
                  engine.POST(`${BASE}/trials`, {
                    params: { path: { line_id: line.line_id } },
                    body: { passages: wanted ?? 50, test_set_from_map: fromMap },
                  }),
                ),
              'The comparison has started.',
            )
          }
        >
          Train and compare both
        </Button>
      </div>
    </section>
  );
}

function OneTrial(props: { line: Line; trial: Trial; onChanged: () => void }) {
  const { line, trial, onChanged } = props;
  const { busy, problem, run } = useOne(onChanged);
  const now = trial.steps.indexOf(trial.step);
  const place = `Step ${formatNumber(now + 1)} of ${formatNumber(trial.steps.length)}: ${STEPS[trial.step]}`;
  return (
    <section aria-label="The newest comparison">
      <div className="cur-copy-head">
        <h3>Comparison of {formatDateTime(trial.started_at)}</h3>
        <StatusLabel tone={STATES[trial.state].tone}>{STATES[trial.state].label}</StatusLabel>
      </div>
      {isOpen(trial) && (
        <>
          <p>{place}</p>
          <Notice
            tone={trial.state === 'waiting' ? 'warn' : 'info'}
            title={trial.reason ?? 'The app works on it.'}
          >
            {trial.next_step} {trial.screen_path && <Link to={trial.screen_path}>Open it</Link>}
          </Notice>
          <Button
            size="small"
            busy={busy !== null}
            onClick={() =>
              void run(
                'cancel',
                () =>
                  unwrap(
                    engine.POST(`${BASE}/trials/{trial_id}/cancel`, {
                      params: { path: { line_id: line.line_id, trial_id: trial.id } },
                    }),
                  ),
                'The comparison is stopped.',
              )
            }
          >
            Stop
          </Button>
        </>
      )}
      {(trial.state === 'failed' || trial.state === 'cancelled') && (
        <Notice
          tone={trial.state === 'failed' ? 'bad' : 'warn'}
          title={trial.reason ?? 'It did not finish.'}
        >
          {trial.next_step} {trial.screen_path && <Link to={trial.screen_path}>Open it</Link>}
        </Notice>
      )}
      {trial.verdict && (
        <Notice tone={VERDICTS[trial.verdict].tone} title={VERDICTS[trial.verdict].title}>
          Each model was trained once, so a part of the difference can come from the training
          itself.
        </Notice>
      )}
      {trial.warnings.map((it) => (
        <Notice key={it} tone="warn" title={it} />
      ))}
      {problem && <ErrorState problem={problem} compact />}
      <Result trial={trial} />
    </section>
  );
}

function Result({ trial }: { trial: Trial }) {
  const begun = trial.sides.some((it) => it.run_id || it.dataset_version_id);
  return (
    <>
      {begun && (
        <div className="cur-scroll">
          <table className="cur-table">
            <caption>The two models</caption>
            <thead>
              <tr>
                <th scope="col">Model</th>
                <th scope="col">Passages</th>
                <th scope="col">Dataset</th>
                <th scope="col">Training</th>
                <th scope="col">Passed cases</th>
              </tr>
            </thead>
            <tbody>
              {trial.sides.map((it) => (
                <tr key={it.side}>
                  <th scope="row">{SIDES[it.side]}</th>
                  <td>{formatNumber(it.passage_count)}</td>
                  <td>
                    {it.dataset_version_id ? (
                      <Link to={`/datasets/versions/${it.dataset_version_id}`}>Open</Link>
                    ) : (
                      '–'
                    )}
                  </td>
                  <td>{it.run_id ? <Link to={`/training/runs/${it.run_id}`}>Open</Link> : '–'}</td>
                  <td>
                    {it.cases === null
                      ? '–'
                      : `${formatNumber(it.passed)} of ${formatNumber(it.cases)}, ${rateText(it)}`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {trial.differences.length > 0 && (
        <div className="cur-scroll">
          <table className="cur-table">
            <caption>The same cases, with the map against without it</caption>
            <thead>
              <tr>
                <th scope="col">Test cases</th>
                <th scope="col">Result</th>
                <th scope="col">Difference</th>
                <th scope="col">Only right with the map</th>
                <th scope="col">Only right without it</th>
              </tr>
            </thead>
            <tbody>
              {trial.differences.map((it) => (
                <tr key={it.name ?? ''}>
                  <th scope="row">
                    {it.name ?? 'All'} ({formatNumber(it.cases)})
                  </th>
                  <td>
                    <StatusLabel tone={DIFFERENCES[it.difference].tone}>
                      {DIFFERENCES[it.difference].label}
                    </StatusLabel>
                  </td>
                  <td>{changeText(it)}</td>
                  <td>{formatNumber(it.fixed)}</td>
                  <td>{formatNumber(it.broken)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function Earlier({ trials }: { trials: Trial[] }) {
  return (
    <details>
      <summary>Earlier comparisons ({formatNumber(trials.length)})</summary>
      <ul className="cur-plain">
        {trials.map((it) => (
          <li key={it.id} className="cur-copy">
            <p>
              {formatDateTime(it.started_at)}:{' '}
              {it.verdict ? VERDICTS[it.verdict].title : (it.reason ?? STATES[it.state].label)}
            </p>
            <Result trial={it} />
          </li>
        ))}
      </ul>
    </details>
  );
}

function isPassages(value: number | null): boolean {
  return value !== null && Number.isInteger(value) && value >= 1 && value <= 5000;
}
