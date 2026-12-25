/** Is tuning worth it for this model line? The answer first, then what it rests on. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  formatDateTime,
  Load,
  Notice,
  PageHeader,
  Refusal,
  type Tab,
  Tabs,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { ago } from './days';
import { EstimateTab } from './estimate/EstimateTab';
import { OptionsTab } from './options/OptionsTab';
import { Overrides, OverruleButton } from './Overrides';
import { FactsTab } from './probe/FactsTab';
import { reportOf } from './review/ReviewCard';
import { AnswerTab } from './verdict/AnswerTab';
import { NextStep } from './verdict/NextStep';
import { SaveVerdict } from './verdict/SaveVerdict';
import type { Part, Verdict } from './verdict/words';
import { CheckAlert } from './watch/CheckAlert';
import { WatchTab } from './watch/WatchTab';
import { TOPICS } from './watch/words';
import { type Line, WithLine } from './WithLine';
import './fit.css';

export function FitScreen(props: ScreenProps) {
  const { projectId } = props;
  const navigate = useNavigate();
  return (
    <div className="nx-stack">
      <PageHeader
        title="Fit check"
        actions={
          projectId && (
            <Button onClick={() => void navigate(reportOf(projectId))}>
              How often it was right
            </Button>
          )
        }
      >
        Whether tuning a model is worth it for one task, before anybody pays for a run.
      </PageHeader>
      <WithLine screen={props}>
        {(line) => projectId && <FitOfLine key={line.id} line={line} projectId={projectId} />}
      </WithLine>
    </div>
  );
}

const PARTS: ReadonlyArray<Tab<Part>> = [
  { id: 'answer', label: 'Answer' },
  { id: 'options', label: 'Cheaper options' },
  { id: 'cost', label: 'Cost and payback' },
  { id: 'facts', label: 'What the model knows' },
  { id: 'watch', label: 'Baseline and changes' },
];

function FitOfLine({ line, projectId }: { line: Line; projectId: string }) {
  const [round, setRound] = useState(0);
  const [query, setQuery] = useSearchParams();
  const part = PARTS.find((it) => it.id === query.get('part'))?.id ?? 'answer';
  const open = (next: Part) => {
    const changedQuery = new URLSearchParams(query);
    changedQuery.set('part', next);
    setQuery(changedQuery, { replace: true });
  };
  const { spot, jump } = useJump();
  // the button of a next step also brings its part into view
  const lead = (next: Part) => {
    open(next);
    jump(next === 'answer' && part === 'answer' ? 'questions' : 'parts');
  };
  const params = { query: { line_id: line.id } };
  const found = useRequest(
    async (signal) => {
      const [start, verdicts, alerts] = await Promise.all([
        unwrap(engine.GET('/api/v1/fit/start-check', { params, signal })),
        unwrap(engine.GET('/api/v1/fit/verdicts', { params, signal })),
        unwrap(
          engine.GET('/api/v1/fit/alerts', {
            params: { query: { project_id: projectId } },
            signal,
          }),
        ),
      ]);
      return { start, verdicts, alert: alerts.find((it) => it.line_id === line.id) };
    },
    [line.id, projectId],
  );
  const { reload } = found;
  const changed = useCallback(() => {
    reload();
    setRound((old) => old + 1);
  }, [reload]);
  // the app can give a new answer by itself while this screen is open
  useLiveReload(TOPICS, changed);
  return (
    <Load state={found} loadingLabel="Loading the answer">
      {({ start, verdicts, alert }) => (
        <div className="nx-stack">
          {alert && <CheckAlert alert={alert} onShow={() => lead('watch')} onSeen={changed} />}
          <div {...spot('answer')} aria-live="polite">
            <Answer
              line={line}
              start={start}
              verdict={verdicts[0]}
              onOpenPart={lead}
              onChanged={changed}
            />
          </div>
          {verdicts[0] && (
            <div className="nx-row">
              <span className="nx-hint">{ageOf(verdicts[0])}</span>
              <SaveVerdict line={line} verdict={verdicts[0]} />
            </div>
          )}
          <Overrides lineId={line.id} round={round} onChanged={changed} />
          <div {...spot('parts')}>
            <Tabs<Part> label="Parts of the fit check" tabs={PARTS} active={part} onChange={open}>
              {part === 'options' ? (
                <OptionsTab line={line} onChanged={changed} />
              ) : part === 'cost' ? (
                <EstimateTab line={line} onSaved={changed} />
              ) : part === 'facts' ? (
                <FactsTab line={line} projectId={projectId} onOpenPart={lead} onChanged={changed} />
              ) : part === 'watch' ? (
                <WatchTab
                  line={line}
                  projectId={projectId}
                  verdictId={verdicts[0]?.id}
                  onChanged={changed}
                />
              ) : (
                <AnswerTab
                  line={line}
                  projectId={projectId}
                  verdicts={verdicts}
                  questions={spot('questions')}
                  onDecided={() => {
                    changed();
                    jump('answer');
                  }}
                  onChanged={changed}
                />
              )}
            </Tabs>
          </div>
        </div>
      )}
    </Load>
  );
}

const ageOf = ({ decided_at }: Verdict) =>
  `Decided ${ago(decided_at)}, ${formatDateTime(decided_at)}.`;

type Spot = 'answer' | 'questions' | 'parts';

/** Brings one place of a long screen into view, and moves the focus of the keyboard there. */
function useJump() {
  const places = useRef<Partial<Record<Spot, HTMLDivElement | null>>>({});
  const [goal, setGoal] = useState<{ to: Spot } | null>(null);
  useEffect(() => {
    const place = goal && places.current[goal.to];
    place?.focus({ preventScroll: true });
    place?.scrollIntoView({ block: 'start' });
  }, [goal]);
  return {
    jump: (to: Spot) => setGoal({ to }),
    spot: (name: Spot) => ({
      className: 'fit-spot',
      tabIndex: -1,
      ref: (element: HTMLDivElement | null) => {
        places.current[name] = element;
      },
    }),
  };
}

/** Why a run may not start although the answer of the rules was yes, or was never asked for. */
const RULES: Record<string, string> = {
  no_verdict: 'A run starts only after somebody has checked whether it is worth it.',
  saving_unknown: 'A run starts only when its saving is known.',
  saving_uncertain: 'A run starts only when the expected case shows a saving.',
  no_saving: 'A run starts only when it saves more than it costs.',
};
const ACTIONS: Record<string, string> = {
  no_verdict: 'open_questions',
  saving_unknown: 'open_estimate',
  saving_uncertain: 'open_estimate',
  no_saving: 'open_estimate',
};

function Answer(props: {
  line: Line;
  start: Schemas['FitStartView'];
  verdict: Verdict | undefined;
  onOpenPart: (part: Part) => void;
  onChanged: () => void;
}) {
  const { line, start, verdict, onOpenPart, onChanged } = props;
  if (start.allowed) {
    const overruled = start.code === 'overruled';
    return (
      <Notice
        tone={overruled ? 'warn' : 'good'}
        title={overruled ? 'A run may start, because somebody overruled the “no”' : start.reason}
        action={
          !overruled &&
          verdict && (
            <NextStep action={verdict.next_step.action} lineId={line.id} onOpenPart={onOpenPart} />
          )
        }
      >
        {[...(overruled ? [] : ['A run may start.']), ...start.notes].map((it) => (
          <p key={it}>{it}</p>
        ))}
      </Notice>
    );
  }
  const rule = RULES[start.code];
  const no = !rule && verdict;
  const action = no ? verdict.next_step.action : (ACTIONS[start.code] ?? '');
  return (
    <Refusal
      title={no ? verdict.headline : 'No run may start for this model line'}
      rule={no ? verdict.decided_by.title : (rule ?? 'A run starts only after a “yes”.')}
      because={no ? why(start, verdict) : [start.reason, ...start.notes].join(' ')}
      nextStep={start.next_step}
      action={
        <div className="nx-row">
          <NextStep action={action} lineId={line.id} onOpenPart={onOpenPart} />
          {start.verdict_id && !line.is_archived && (
            <OverruleButton lineId={line.id} onDone={onChanged} />
          )}
        </div>
      }
    />
  );
}

/** The fact, the limit it was held against, and what has happened since. */
function why(start: Schemas['FitStartView'], { decided_by }: Verdict): string {
  // the engine names the person whose override has ended, in front of the reason
  const fact = start.code === 'override_ended' ? start.reason : decided_by.detail;
  const limit = decided_by.limit ? [`The limit is ${decided_by.limit}.`] : [];
  return [fact, ...limit, ...start.notes].join(' ');
}
