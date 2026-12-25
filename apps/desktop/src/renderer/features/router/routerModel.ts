/** A router model that learned from test results, in words (RTR-15). */
import type { Schemas } from '@nexgile/api-client';
import { formatNumber, plural, type Tone } from '@nexgile/ui';
import { percentOf } from './confidence';
import type { LogDetails } from './log';
import { money } from './prices';

export type RouterModels = Schemas['RouterModels'];
export type RouterModelTask = Schemas['RouterModelTask'];
export type RouterModel = Schemas['RouterModelView'];
export type Exam = Schemas['RouterModelExam'];
export type Answer = Schemas['RouterModelAnswer'];
type Way = Schemas['RouterModelWay'];
type Change = Schemas['RouterModelChange'];

export function stateOf(model: RouterModel | null): { tone: Tone; words: string } {
  if (model === null) return { tone: 'quiet', words: 'Not trained yet' };
  if (model.state === 'running') return { tone: 'info', words: 'In training' };
  if (model.state === 'failed') return { tone: 'bad', words: 'The training ended early' };
  if (!model.is_on) return { tone: 'quiet', words: 'Off. The rules decide' };
  return model.works_with.length > 0 && !model.moves_in_steps
    ? { tone: 'good', words: 'On' }
    : { tone: 'warn', words: 'On, but it rests' };
}

const againstBest = ({ best, router }: Exam) => ({
  amount_micros: String(
    Number(best.whole_cost.amount_micros) - Number(router.whole_cost.amount_micros),
  ),
  currency: best.whole_cost.currency,
});

const quoted = (names: readonly string[]) => names.map((name) => `“${name}”`).join(', ');

/** What the exam says about one rule, and what follows from it. */
export function resultOf(exam: Exam): { tone: Tone; words: string; why: string } {
  const between = `between ${money(exam.saves_at_least)} and ${money(exam.saves_at_most)}`;
  switch (exam.result) {
    case 'better':
      return {
        tone: 'good',
        words: 'The router model is better',
        why: `For 1,000 requests it saves ${money(exam.saves)} against this rule, with 95% certainty ${between}. Against always taking “${exam.best_name}”, it saves ${money(againstBest(exam))}.`,
      };
    case 'same_choices':
      return {
        tone: 'quiet',
        words: 'It chooses like the rule',
        why: `It took another model in only ${formatNumber(exam.other_choices)} of ${plural(exam.cases, 'case', 'cases')}. So this rule decides alone.`,
      };
    case 'best_model_is_as_good':
      return {
        tone: 'info',
        words: 'One model for everything does as well',
        why: `Let the rule send all of these requests to “${exam.best_name}”. That is simpler and costs no more. The router model does not decide here.`,
      };
    case 'not_certain':
      return {
        tone: 'quiet',
        words: 'It is not better for certain',
        why: `For 1,000 requests it saves ${between}, with 95% certainty. Below zero, it costs more. So this rule decides alone.`,
      };
  }
}

/** For example “Requests of data class “internal”, for the region “eu””. Null: all that the rule gets. */
export function requestsOf(exam: Exam): string | null {
  const said = [
    exam.data_class && `data class “${exam.data_class}”`,
    exam.region && `region “${exam.region}”`,
    exam.user_group && `user group “${exam.user_group}”`,
  ].filter(Boolean);
  return said.length > 0 ? `For example, a request with ${said.join(', ')}` : null;
}

export const sharesOf = ({ models }: Pick<Way, 'models'>) =>
  models
    .filter((share) => share.percent > 0)
    .map((share) => `${percentOf(share.percent)} ${share.name}`);

/** Why the questions of today are not those that it learned from. */
export function changeWords({ kind, name, now_percent, exam_percent }: Change): string {
  const [now, before] = [percentOf(now_percent), percentOf(exam_percent)];
  switch (kind) {
    case 'unknown_questions':
      return `${now} of the questions are unlike the test cases. In the exam it was ${before}.`;
    case 'not_sure':
      return `It is not sure enough for ${now} of the questions. In the exam it was ${before}.`;
    case 'other_models':
      return `It wants “${name}” for ${now} of the questions. In the exam it was ${before}.`;
  }
}

/** Models that may get this task, but that the router model has never seen. */
export function unseenBy(model: RouterModel, task: RouterModelTask): string[] {
  const known = new Set(model.models.map((one) => one.target_id));
  return task.models
    .filter((one) => one.problem === null && !known.has(one.target_id))
    .map((one) => one.name);
}

/** Why the button to switch it on does nothing. Null: it can go on. */
export function whyNotOn(model: RouterModel): string | null {
  if (model.works_with.length > 0) return null;
  return model.exams.length === 0
    ? 'No rule of the policy lets it choose between two of its models.'
    : 'It is not better than the rules on cases that it has not seen.';
}

export const rulesOf = (model: RouterModel) => quoted(model.works_with);

/** Who would answer, and why. */
export function answerWords(answer: Answer): { title: string; why: string } {
  const title = `“${answer.target_name}” would answer it.`;
  const votes = percentOf(answer.confidence * 100);
  if (!answer.is_familiar) {
    return { title, why: 'The question is unlike the test cases, so the rule decides.' };
  }
  if (!answer.decided) {
    return {
      title,
      why: `Only ${votes} of the votes in the router model are for another one, so the rule decides.`,
    };
  }
  return answer.target_name === answer.rule_target_name
    ? { title, why: 'The rule would take the same model.' }
    : {
        title,
        why: `The rule would take “${answer.rule_target_name}”, but ${votes} of the votes in the router model are against it.`,
      };
}

/** What it said about one request of the log. */
export function routerModelFacts({ router_model: said }: LogDetails) {
  if (!said) return [];
  const votes = percentOf(said.confidence * 100);
  const words = !said.is_familiar
    ? 'The question is unlike its test cases, so the rule decided'
    : said.decided
      ? `It chose “${said.target_name}”, with ${votes} of its votes`
      : `It would have taken “${said.target_name}”, but with only ${votes} of its votes, so the rule decided`;
  return [
    { label: 'Router model', value: words },
    {
      label: 'Its guess for a good answer',
      value: said.chances
        .map((chance) => `${chance.target_name} ${percentOf(chance.percent)}`)
        .join(', '),
    },
  ];
}
