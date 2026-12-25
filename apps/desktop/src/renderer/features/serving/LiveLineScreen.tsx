/** One model line: which version is live, another one in its place, and the way back (SRV-4). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  plural,
  SelectField,
  StatusLabel,
  TextField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import './chat.css';
import { CopiesCard } from './CopiesCard';
import { LineFigures } from './LineFigures';
import {
  isSwitching,
  type LiveLineDetail,
  MODES,
  nameOf,
  STATES,
  SWITCHES,
  type VersionSwitch,
} from './words';

const LOOK_MS = { moving: 700, quiet: 10_000 };

export function LiveLineScreen({ params }: ScreenProps) {
  const lineId = params['lineId'] ?? '';
  const line = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/serving/lines/{line_id}', {
          params: { path: { line_id: lineId } },
          signal,
        }),
      ),
    [lineId],
  );
  const { reload } = line;
  const last = line.status === 'ready' ? line.data.last_switch : null;
  const isMoving =
    isSwitching(last) || (line.status === 'ready' && line.data.live?.state === 'starting');
  useEffect(() => {
    const timer = setInterval(reload, isMoving ? LOOK_MS.moving : LOOK_MS.quiet);
    return () => clearInterval(timer);
  }, [isMoving, reload]);

  const wasSwitching = useRef(false);
  useEffect(() => {
    const now = isSwitching(last);
    if (wasSwitching.current && !now && last) {
      announce(`${nameOf(last)}: ${SWITCHES[last.state].word}`);
    }
    wasSwitching.current = now;
  }, [last]);

  return (
    <div className="nx-stack">
      <PageHeader
        title={line.status === 'ready' ? `Live version: ${line.data.line_name}` : 'Live version'}
        trail={<Link to="/serving/live">Live versions</Link>}
      >
        A new version starts beside the old one and answers a test question. Only then do users
        reach it.
      </PageHeader>
      <Load state={line} loadingLabel="Loading the model line">
        {(data) => <Line line={data} onChanged={reload} />}
      </Load>
    </div>
  );
}

/** Runs a call, and keeps what went wrong for the card that asked. */
function useAct(onChanged: () => void) {
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  async function act(work: () => Promise<unknown>) {
    setProblem(null);
    setBusy(true);
    try {
      await work();
      return true;
    } catch (error) {
      setProblem(toProblem(error));
      return false;
    } finally {
      setBusy(false);
      onChanged();
    }
  }
  return { act, problem, busy };
}

const switchTo = (lineId: string, versionId: string, more: object = {}) =>
  unwrap(
    engine.POST('/api/v1/serving/lines/{line_id}/switch', {
      params: { path: { line_id: lineId } },
      body: { version_id: versionId, allow_break: false, ...more },
    }),
  );

interface PartProps {
  line: LiveLineDetail;
  onChanged: () => void;
}

function Line({ line, onChanged }: PartProps) {
  const last = line.last_switch;
  return (
    <>
      {last && isSwitching(last) && (
        <Notice tone="info" title={`${nameOf(last)}: ${SWITCHES[last.state].word}`}>
          {line.live
            ? `${line.live.name} answers until the new version is ready.`
            : 'A large model needs some minutes to load.'}
        </Notice>
      )}
      {last?.state === 'needs_consent' && <Consent change={last} line={line} {...{ onChanged }} />}
      {last?.state === 'failed' && (
        <Notice tone="bad" title={`${nameOf(last)} failed. ${last.reason ?? ''}`}>
          {last.next_step}
        </Notice>
      )}
      <Now line={line} onChanged={onChanged} />
      <CopiesCard lineId={line.line_id} />
      <GuardrailsCard lineId={line.line_id} />
      <LineFigures lineId={line.line_id} />
      <Another line={line} onChanged={onChanged} />
      <Card title="Last changes">
        <DataTable
          label="Last changes"
          layout="fit"
          rows={line.switches}
          rowId={(change) => change.id}
          whenEmpty={<EmptyState title="Nothing was switched yet" />}
          columns={[
            { id: 'at', header: 'When', cell: (it) => formatDateTime(it.started_at) },
            { id: 'what', header: 'What', cell: nameOf },
            {
              id: 'state',
              header: 'Result',
              cell: (it) => (
                <>
                  <StatusLabel tone={SWITCHES[it.state].tone}>
                    {SWITCHES[it.state].word}
                  </StatusLabel>
                  {it.had_break && ' With a short break.'}
                </>
              ),
            },
            { id: 'why', header: 'Reason', cell: (it) => it.reason ?? '', grow: 2 },
          ]}
        />
      </Card>
    </>
  );
}

function Consent({ change, line, onChanged }: PartProps & { change: VersionSwitch }) {
  const { act, problem, busy } = useAct(onChanged);
  return (
    <Notice
      tone="warn"
      title={`${nameOf(change)} needs a short break.`}
      action={
        <Button
          busy={busy}
          onClick={() =>
            act(() => switchTo(line.line_id, change.to_version_id, { allow_break: true }))
          }
        >
          Switch with a short break
        </Button>
      }
    >
      {change.reason} Nothing has changed yet. Without a break, stop another model first and switch
      again.
      {problem && <ErrorState problem={problem} compact />}
    </Notice>
  );
}

function Now({ line, onChanged }: PartProps) {
  const { act, problem, busy } = useAct(onChanged);
  const [asking, setAsking] = useState(false);
  const { live, way_back: back } = line;
  const isBusy = isSwitching(line.last_switch);
  const blocked = isBusy ? 'Wait until the switch has ended.' : null;
  const path = { line_id: line.line_id };

  const rollBack = () =>
    act(() =>
      unwrap(
        engine.POST('/api/v1/serving/lines/{line_id}/rollback', { params: { path }, body: {} }),
      ),
    );
  const takeDown = async () => {
    await act(() =>
      unwrap(
        engine.POST('/api/v1/serving/lines/{line_id}/take-down', { params: { path }, body: {} }),
      ),
    );
    setAsking(false);
  };

  return (
    <Card title="Answers real users now">
      {!live && <p>No version of this model line answers real users.</p>}
      {live && (
        <>
          <KeyValueList
            items={[
              {
                label: 'Version',
                value: <Link to={`/registry/versions/${live.version_id}`}>{live.name}</Link>,
              },
              {
                label: 'State',
                value: (
                  <StatusLabel tone={STATES[live.state].tone}>
                    {STATES[live.state].word}
                  </StatusLabel>
                ),
              },
              { label: 'Since', value: live.since ? formatDateTime(live.since) : 'unknown' },
              {
                label: 'Weights',
                value: (
                  <>
                    {live.precision ?? 'unknown'}.{' '}
                    <Link to={`/serving/builds/${live.version_id}`}>Look at smaller builds</Link>
                  </>
                ),
              },
              {
                label: 'Elsewhere',
                value: (
                  <Link to={`/serving/outside?line=${line.line_id}`}>Send it to another place</Link>
                ),
              },
            ]}
          />
          {live.unlike_tests && (
            <Notice tone="info" title="Something is not as in its tests.">
              {live.unlike_tests} To be sure, test it again here.
            </Notice>
          )}
          {live.state === 'failed' && (
            <Notice
              tone="bad"
              title={live.reason ?? `${live.name} does not run.`}
              action={
                <Button
                  busy={busy}
                  blockedReason={blocked}
                  onClick={() => act(() => switchTo(line.line_id, live.version_id))}
                >
                  Start it again
                </Button>
              }
            >
              {live.next_step}
            </Notice>
          )}
        </>
      )}
      {back && (
        <p>
          {back.ready_until
            ? `${back.name} is still loaded until ${formatDateTime(back.ready_until)}, so going back takes a moment.`
            : `Going back to ${back.name} takes as long as it needs to load.`}
          {live && ` ${live.name} then needs a new release before it can come back.`}
        </p>
      )}
      <div className="sv-foot">
        {back && (
          <Button
            variant={live ? 'secondary' : 'primary'}
            icon="refresh"
            busy={busy}
            blockedReason={blocked}
            onClick={rollBack}
          >
            {live ? `Roll back to ${back.name}` : `Switch ${back.name} on again`}
          </Button>
        )}
        {live && (
          <Button variant="danger" blockedReason={blocked} onClick={() => setAsking(true)}>
            Take the line down
          </Button>
        )}
      </div>
      {problem && <ErrorState problem={problem} compact />}
      <ConfirmDialog
        open={asking}
        title={`Take “${line.line_name}” down?`}
        confirmLabel="Take it down"
        cancelLabel="Keep it running"
        onConfirm={takeDown}
        onClose={() => setAsking(false)}
      >
        Real users of this model line get no answers any more, and the memory is free again. You can
        switch {live?.name} on again at any time.
      </ConfirmDialog>
    </Card>
  );
}

/** One line about the guardrails, and the way to them. */
function GuardrailsCard({ lineId }: { lineId: string }) {
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/serving/lines/{line_id}/guardrails', {
          params: { path: { line_id: lineId } },
          signal,
        }),
      ),
    [lineId],
  );
  return (
    <Card
      title="Guardrails"
      actions={<Link to={`/serving/live/${lineId}/guardrails`}>Open the guardrails</Link>}
    >
      <Load state={found} loadingLabel="Loading the guardrails">
        {({ settings, small_models: models }) => {
          const { tone, word } = MODES[settings.mode];
          const active = settings.rules.filter((it) => it.enabled).length;
          const broken = models.find((it) => it.state === 'failed');
          return (
            <>
              <p>
                <StatusLabel tone={tone}>{word}</StatusLabel>{' '}
                {settings.mode === 'off'
                  ? 'Nobody checks what goes in and what comes out.'
                  : `${plural(active, 'rule checks', 'rules check')} what goes in and what comes out.`}
              </p>
              {broken && (
                <Notice tone="bad" title="A small model that a rule asks does not run.">
                  {broken.reason}
                </Notice>
              )}
            </>
          );
        }}
      </Load>
    </Card>
  );
}

function Another({ line, onChanged }: PartProps) {
  const { act, problem, busy } = useAct(onChanged);
  const [chosen, setChosen] = useState('');
  const [reason, setReason] = useState('');
  const choices = line.choices.filter((it) => !it.is_live);
  const isBusy = isSwitching(line.last_switch);
  const missing = choices.find((it) => it.blocked_reason);

  async function start() {
    const done = await act(() =>
      switchTo(line.line_id, chosen, reason.trim() ? { reason: reason.trim() } : {}),
    );
    if (done) {
      setChosen('');
      setReason('');
    }
  }

  return (
    <Card title={line.live ? 'Switch to another version' : 'Switch a version on'}>
      {choices.length === 0 ? (
        <p>There is no other version of this model line. A finished training adds one.</p>
      ) : (
        <div className="nx-stack">
          <SelectField
            label="Version"
            placeholder="Choose a version"
            value={chosen}
            onChange={setChosen}
            options={choices.map((it) => ({
              value: it.version_id,
              label: it.name,
              ...(it.blocked_reason ? { blockedReason: 'not released' } : {}),
            }))}
          />
          {missing && (
            <p className="nx-hint">
              {missing.blocked_reason} {missing.next_step}{' '}
              <Link to={`/registry/versions/${missing.version_id}`}>Look at {missing.name}</Link>
            </p>
          )}
          <TextField
            label="Reason"
            optional
            hint="It goes into the activity log."
            value={reason}
            onChange={setReason}
          />
          {problem && <ErrorState problem={problem} compact />}
          <p>
            <Button
              variant="primary"
              busy={busy}
              blockedReason={
                isBusy
                  ? 'Wait until the switch has ended.'
                  : chosen
                    ? null
                    : 'Choose a version first.'
              }
              onClick={start}
            >
              Switch
            </Button>
          </p>
        </div>
      )}
    </Card>
  );
}
