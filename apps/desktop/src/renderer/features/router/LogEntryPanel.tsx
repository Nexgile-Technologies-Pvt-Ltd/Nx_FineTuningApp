/** One decision: why this model was chosen, and why the others were not. */
import { unwrap } from '@nexgile/api-client';
import {
  formatDateTime,
  formatMoney,
  formatNumber,
  KeyValueList,
  Load,
  NO_VALUE,
  Notice,
  SidePanel,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import { CandidatesTable, decisionFacts } from './CandidatesTable';
import { conversationFacts, hardCaseFacts } from './hard';
import { DETAILS, errorWords, type LogDetails, OUTCOMES, timeWords } from './log';
import { routerModelFacts } from './routerModel';
import { milliseconds } from './words';

export function LogEntryPanel(props: { entryId: string | null; onClose: () => void }) {
  return (
    <SidePanel
      open={props.entryId !== null}
      title="One decision"
      size="large"
      onClose={props.onClose}
    >
      {props.entryId && <Entry key={props.entryId} entryId={props.entryId} />}
    </SidePanel>
  );
}

function Entry({ entryId }: { entryId: string }) {
  const details = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/router/log/entries/{entry_id}', {
          params: { path: { entry_id: entryId } },
          signal,
        }),
      ),
    [entryId],
  );
  return (
    <Load state={details} loadingLabel="Loading the decision">
      {(loaded) => <Details {...loaded} />}
    </Load>
  );
}

function Details(details: LogDetails) {
  const { entry, candidates } = details;
  const outcome = OUTCOMES[entry.result];
  return (
    <div className="nx-stack">
      <Notice tone={entry.target_id ? 'info' : 'bad'} title={entry.reason}>
        {entry.error_code &&
          entry.error_code !== 'router.no_model_allowed' &&
          errorWords(entry.error_code)}
      </Notice>
      {candidates.length > 0 && <CandidatesTable candidates={candidates} />}
      <KeyValueList
        items={[
          {
            label: 'Result',
            value: <StatusLabel tone={outcome.tone}>{outcome.words}</StatusLabel>,
          },
          { label: 'Agent', value: entry.agent_name },
          { label: 'Arrived', value: formatDateTime(entry.at, { seconds: true }) },
          {
            label: 'Policy',
            value: entry.policy_number ? `Version ${entry.policy_number}` : 'None yet',
          },
          ...decisionFacts({ ...details, ...entry }),
          ...said(details),
          ...conversationFacts(details),
          ...hardCaseFacts(details),
          ...routerModelFacts(details),
          { label: 'Tokens of the request', value: tokens(entry) },
          { label: 'Tokens of the answer', value: formatNumber(entry.output_tokens) },
          ...(entry.usage_estimated
            ? [
                {
                  label: 'Tokens and cost',
                  value: 'Estimated, because the model did not count its tokens for this answer',
                },
              ]
            : []),
          {
            label: 'Cost',
            value: entry.cost
              ? formatMoney(Number(entry.cost.amount_micros), entry.cost.currency)
              : 'Not known. The price or the number of tokens is missing, or the request has just ended',
          },
          { label: 'Time to the first word', value: timeWords(entry.first_token_ms) },
          { label: 'Time in all', value: timeWords(entry.total_ms) },
          {
            label: 'Of this, added by the gateway',
            value: entry.added_ms === null ? NO_VALUE : milliseconds(entry.added_ms),
          },
          { label: 'ID of the request', value: <code>{entry.id}</code> },
        ]}
      />
      <p className="nx-hint">
        The log does not hold the text of the request or of the answer. Prices are those of the time
        when the request arrived.
      </p>
    </div>
  );
}

function tokens({ input_tokens, cached_input_tokens }: LogDetails['entry']): string {
  const all = formatNumber(input_tokens);
  return cached_input_tokens ? `${all}, of which ${formatNumber(cached_input_tokens)} cached` : all;
}

/** What the agent said about the request, as far as the policy knows it. */
function said({ details, unknown_details }: LogDetails) {
  const items = Object.entries(DETAILS).flatMap(([name, label]) => {
    const value = details[name];
    if (unknown_details.includes(name)) {
      return [{ label, value: 'A word that the policy does not know, so the strictest counted' }];
    }
    if (value === null || value === undefined || value === false) return [];
    if (value === true) return [{ label, value: 'Yes' }];
    return [{ label, value: typeof value === 'number' ? formatNumber(value) : value }];
  });
  if (details.repeated_passage) {
    const value = 'A passage of it repeats in many questions that count as hard cases';
    items.push({ label: 'The question', value });
  }
  return items;
}
