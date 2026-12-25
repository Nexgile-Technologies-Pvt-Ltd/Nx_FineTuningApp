/** Send a released version to another place: first what speaks against it, then what it costs. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  CheckboxField,
  Dialog,
  ErrorState,
  formatBytes,
  formatMoney,
  KeyValueList,
  Load,
  Notice,
  type Problem,
  SelectField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { type OutsidePlace, PLACES } from './words';

interface SendProps {
  places: OutsidePlace[];
  /** The model line to begin with. */
  line: string | null;
  onSent: () => void;
  onClose: () => void;
}

export function SendDialog({ places, line: first, onSent, onClose }: SendProps) {
  const [line, setLine] = useState<string>(first ?? '');
  const [version, setVersion] = useState('');
  const [place, setPlace] = useState(places[0]?.id ?? '');
  const [fine, setFine] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  const lines = useRequest((signal) => unwrap(engine.GET('/api/v1/serving/lines', { signal })), []);
  const detail = useRequest(
    async (signal) =>
      line
        ? unwrap(
            engine.GET('/api/v1/serving/lines/{line_id}', {
              params: { path: { line_id: line } },
              signal,
            }),
          )
        : null,
    [line],
  );
  const forecast = useRequest(
    async (signal) =>
      version && place
        ? unwrap(
            engine.GET('/api/v1/serving/versions/{version_id}/places/{place_id}', {
              params: { path: { version_id: version, place_id: place } },
              signal,
            }),
          )
        : null,
    [version, place],
  );
  const seen = forecast.status === 'ready' ? forecast.data : null;
  const choices = detail.status === 'ready' ? (detail.data?.choices ?? []) : [];
  const blocked = !seen
    ? 'Choose a version and a place first.'
    : !seen.can_send
      ? 'See above what speaks against it.'
      : seen.hourly_micros == null && !fine
        ? 'Confirm the cost first.'
        : null;

  async function send() {
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/serving/versions/{version_id}/outside', {
          params: { path: { version_id: version } },
          body: { place_id: place, cost_is_fine: fine },
        }),
      );
      announce('The version is on its way.');
      onSent();
      onClose();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      title="Send a version to another place"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" busy={busy} blockedReason={blocked} onClick={send}>
            {seen ? `Send ${seen.version_name} to “${seen.place.name}”` : 'Send it'}
          </Button>
        </>
      }
    >
      <div className="nx-stack">
        <Load state={lines} loadingLabel="Loading the model lines">
          {({ items }) => (
            <SelectField
              label="Model line"
              placeholder="Choose a model line"
              value={line}
              onChange={(id) => {
                setLine(id);
                setVersion('');
              }}
              options={items.map((it) => ({
                value: it.line_id,
                label: `${it.line_name} (${it.project_name})`,
              }))}
            />
          )}
        </Load>
        {detail.status === 'error' && <ErrorState problem={detail.problem} compact />}
        <SelectField
          label="Version"
          hint="Only a released version can go to another place."
          placeholder={
            line && detail.status === 'ready' && choices.length === 0
              ? 'This model line has no version'
              : 'Choose a version'
          }
          value={version}
          onChange={setVersion}
          options={choices.map((it) => ({
            value: it.version_id,
            label: it.name,
            // The live version cannot be switched on again, but it can go to another place.
            ...(it.blocked_reason && !it.is_live ? { blockedReason: 'not released' } : {}),
          }))}
        />
        <SelectField
          label="Place"
          value={place}
          onChange={setPlace}
          options={places.map((it) => ({
            value: it.id,
            label: `${it.name} (${PLACES[it.kind]}, ${it.region})`,
          }))}
        />
        {version && (
          <Load state={forecast} loadingLabel="Checking whether the place can run it">
            {(data) => data && <Forecast data={data} fine={fine} onFine={setFine} />}
          </Load>
        )}
        {problem && <ErrorState problem={problem} compact />}
      </div>
    </Dialog>
  );
}

interface ForecastProps {
  data: Schemas['SendForecast'];
  fine: boolean;
  onFine: (fine: boolean) => void;
}

function Forecast({ data, fine, onFine }: ForecastProps) {
  const { place, findings } = data;
  const hosts = [...new Set(data.addresses.map((it) => it.host))];
  return (
    <>
      {findings.map((it) => {
        const rule = it.link && (
          <a href={it.link} target="_blank" rel="noreferrer">
            Read the rule of the place
          </a>
        );
        return (
          <Notice
            key={it.problem}
            tone={it.stops ? 'bad' : 'warn'}
            title={it.problem}
            action={rule}
          >
            {it.next_step}
          </Notice>
        );
      })}
      {data.can_send && (
        <>
          <KeyValueList
            items={[
              {
                label: 'Files',
                value: `${formatBytes(data.size_bytes)} go to ${hosts.join(', ')}`,
              },
              {
                label: 'Cost',
                value:
                  data.hourly_micros == null
                    ? 'Nobody knows'
                    : `${formatMoney(data.hourly_micros, data.currency ?? 'USD')} for each hour${data.is_always_paid ? ', also without questions' : ' in which it answers'}`,
              },
            ]}
          />
          <p>
            From then on, the texts of the questions that somebody sends to this copy go to{' '}
            {place.region}. The guardrails of the model line check them here first.
          </p>
          {data.hourly_micros == null && (
            <>
              <Notice tone="warn" title="Nobody knows what this costs there.">
                {data.price_unknown_because}{' '}
                <Link to="/pricing">Enter the price in the price book</Link>, so that the cost
                reports are complete.
              </Notice>
              <CheckboxField
                label={
                  data.is_always_paid
                    ? 'I know what it costs there for every hour, and that is fine'
                    : 'I know what it costs there, and that is fine'
                }
                hint="Your name and this answer go to the activity log."
                checked={fine}
                onChange={onFine}
              />
            </>
          )}
        </>
      )}
    </>
  );
}
