/** The methods to choose from, each with when to use it and when not (TRN-11). */
import { type FormState, RadioField } from '@nexgile/ui';
import type { Advice } from './advice';
import { Source } from './advice';
import type { FirstMethod, LaunchValues, PairsMethod, Tuning } from './choices';
import type { Recommendation } from './data';
import { ToolsChoice } from './agents';
import { GraderChoice } from './graders';

type Offer = Recommendation['offers'][number];

function option<V extends string>(offer: Offer) {
  return {
    value: offer.value as V,
    label: offer.experimental ? `${offer.name}, experimental` : offer.name,
    hint: (
      <>
        {offer.when} <strong>Not when:</strong> {offer.when_not}
        {offer.experimental && ' The training library may still change or remove it.'}
      </>
    ),
    // The chosen one stays open, so that it can be seen. The card above says what is wrong.
    ...(!offer.fits && !offer.chosen && { blockedReason: `Does not fit: ${offer.reason}` }),
  };
}

export function MethodChoice(props: {
  advice: Advice;
  form: FormState<LaunchValues>;
  pairsOnly: boolean;
  begin: boolean;
  place: { projectId: string; lineId: string };
}) {
  const { advice, form, pairsOnly, begin, place } = props;
  const { offers } = advice.now;
  const at = (place: Offer['place']) => offers.filter((it) => it.place === place);
  const first = at('first');
  const pairs = at('pairs');
  const tuning = at('tuning');
  if (offers.length === 0) return null;
  return (
    <section className="tr-methods" aria-label="Methods">
      {!pairsOnly && first.length > 0 && (
        <RadioField<FirstMethod>
          label="What the first part learns from"
          options={first.map((it) => option<FirstMethod>(it))}
          {...form.field('method')}
        />
      )}
      {!pairsOnly && form.values.method === 'grpo' && form.values.dataset && (
        <>
          <GraderChoice {...place} dataset={form.values.dataset} {...form.field('grader')} />
          <ToolsChoice {...place} form={form} />
        </>
      )}
      {form.values.preferences && pairs.length > 0 && (
        <RadioField<PairsMethod>
          label="How it learns from the pairs"
          options={pairs.map((it) => option<PairsMethod>(it))}
          {...form.field('pairs_method')}
        />
      )}
      {!begin && tuning.length > 0 && (
        <RadioField<Tuning>
          label="What is trained"
          options={tuning.map((it) => option<Tuning>(it))}
          {...form.field('tuning')}
          onChange={(value) => {
            form.set('tuning', value);
            // Weights in 8 or 4 bits cannot train.
            if (value === 'none') form.set('bits', '16');
          }}
        />
      )}
      <details className="tr-more">
        <summary>Where these texts come from</summary>
        <ul className="tr-limits">
          {offers.map((it) => (
            <li key={`${it.place} ${it.value}`}>
              <strong>{it.name}:</strong> <Source source={it.source} />
              {!it.fits && <> Does not fit this data: {it.reason}</>}
            </li>
          ))}
        </ul>
      </details>
    </section>
  );
}
