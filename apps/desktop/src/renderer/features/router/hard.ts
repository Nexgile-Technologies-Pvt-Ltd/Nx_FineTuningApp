/** What a hard case and a conversation are called on the screen. */
import { formatMoney, formatNumber, NO_VALUE } from '@nexgile/ui';
import type { LogDetails } from './log';

const CHECKS: Record<string, string> = {
  empty: 'The answer was empty.',
  cut_off: 'The answer was cut off, because it was too long.',
  no_tool_call: 'The answer had to call a tool, and did not.',
  unknown_tool: 'The answer called a tool that does not exist.',
  arguments_not_json: 'The answer called a tool in a way that nobody can read.',
  wrong_arguments: 'The answer called a tool with wrong values.',
  not_json: 'The answer was not JSON, but the agent had asked for it.',
  wrong_fields: 'The answer was JSON, but not in the form that the agent had asked for.',
};

const OUTCOMES: Record<NonNullable<LogDetails['hard_case']>['outcome'], string> = {
  passed_up: 'A stronger model answered',
  not_allowed: 'It stayed with its model, because the stronger one was not allowed',
  failed: 'It stayed with its model, because the stronger one gave no answer',
  next_question: 'The answer was on its way already, so the next question goes to a stronger model',
  stays: 'A stronger model had this conversation already',
};

/** 0.4567 becomes “46%”. A small share must not look like zero. */
export function percent(share: number): string {
  const value = share * 100;
  return `${formatNumber(value !== 0 && value < 10 ? Math.round(value * 10) / 10 : Math.round(value))}%`;
}

type HardCase = NonNullable<LogDetails['hard_case']>;

function signWords({ signal, what, value, limit }: HardCase): string {
  if (value === null || limit === null) return CHECKS[what ?? ''] ?? what ?? NO_VALUE;
  if (signal === 'low_confidence') {
    return `The model was ${percent(value)} sure of its answer. The policy wants at least ${percent(limit)}.`;
  }
  if (what === 'longer_than_training') {
    return `The question has ${formatNumber(value)} words. Those in the training data have up to ${formatNumber(limit)}.`;
  }
  return `${percent(value)} of the words of the question are not in the training data. Up to ${percent(limit)} is usual.`;
}

export function hardCaseFacts({ hard_case: hard, confidence }: LogDetails) {
  const facts = [];
  if (hard) {
    const why = hard.outcome === 'passed_up' || !hard.reason ? '' : `. ${hard.reason}`;
    facts.push({ label: 'Hard case', value: `${OUTCOMES[hard.outcome]}${why}` });
    if (hard.signal) facts.push({ label: 'Its sign', value: signWords(hard) });
    if (hard.outcome !== 'stays') {
      facts.push({ label: 'Model for hard cases', value: hard.to_target_name });
    }
    if (hard.first) {
      const { target_name, input_tokens, output_tokens, cost } = hard.first;
      const amount = cost
        ? `It cost ${formatMoney(Number(cost.amount_micros), cost.currency)} more`
        : 'Its cost is not known';
      facts.push({
        label: 'First answer, which nobody got',
        value: `${target_name}, ${formatNumber(input_tokens)} tokens in and ${formatNumber(output_tokens)} out. ${amount}`,
      });
    }
  }
  if (confidence !== null) facts.push({ label: 'Confidence', value: percent(confidence) });
  return facts;
}

export function conversationFacts({ conversation: known }: LogDetails) {
  if (!known?.state) return [];
  const words =
    known.state === 'new'
      ? 'This was its first question'
      : known.state === 'kept'
        ? 'It kept its model'
        : `It had “${known.from_target_name}” before. ${known.reason}`;
  const how = known.known_by === 'text' ? '. The gateway knew it by its messages' : '';
  return [{ label: 'Conversation', value: `${words.replace(/\.$/, '')}${how}` }];
}
