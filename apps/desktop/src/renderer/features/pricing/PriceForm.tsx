/** Enter a price by hand. When another one starts on the same day, the user chooses. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Form,
  Notice,
  NumberField,
  RadioField,
  SelectField,
  TextField,
  toProblem,
  useForm,
  formatDate,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';
import { type PathKind, pathKindLabel, type Price, priceLabel, today } from './text';

interface Values {
  kind: 'token' | 'gpu';
  item: string;
  pathKind: Exclude<PathKind, 'own_gpu'>;
  provider: string;
  region: string;
  currency: string;
  input: string;
  output: string;
  cachedInput: string;
  cacheWrite: string;
  hourly: string;
  startsOn: string;
  readOn: string;
  sourceUrl: string;
  sourceNote: string;
  choice: '' | 'keep' | 'replace';
  reason: string;
}

const WAYS = (['direct', 'marketplace', 'cloud_region'] as const).map((value) => ({
  value,
  label: pathKindLabel(value),
}));

/** "4" micro-units text to the text that a person would type. */
const typed = (amount: Schemas['Money'] | null | undefined): string =>
  amount ? String(Number(amount.amount_micros) / 1_000_000) : '';

function start(from: Price | null): Values {
  const [rate] = from?.rates ?? [];
  return {
    kind: from?.kind ?? 'token',
    item: from?.item ?? '',
    pathKind: from && from.path_kind !== 'own_gpu' ? from.path_kind : 'direct',
    provider: from?.provider ?? '',
    region: from?.region ?? '',
    currency: from?.currency ?? 'USD',
    input: typed(rate?.input),
    output: typed(rate?.output),
    cachedInput: typed(rate?.cached_input),
    cacheWrite: typed(rate?.cache_write),
    hourly: typed(from?.hourly),
    startsOn: today(),
    readOn: today(),
    sourceUrl: from?.source_url ?? '',
    sourceNote: from?.source_note ?? '',
    choice: '',
    reason: '',
  };
}

/** "Amazon Bedrock" becomes "amazon-bedrock", so that one provider never gets two names. */
export const plainName = (text: string): string => text.trim().toLowerCase().replace(/\s+/g, '-');

const pathOf = (values: Values): string =>
  [
    values.kind === 'gpu' ? 'own_gpu' : values.pathKind,
    plainName(values.provider),
    plainName(values.region),
  ]
    .filter(Boolean)
    .join(':');

function check(values: Values, clash: Price | null) {
  const needs = (text: string, message: string) => (text.trim() ? null : message);
  const gpu = values.kind === 'gpu';
  return {
    item: needs(values.item, gpu ? 'Enter the GPU.' : 'Enter the model.'),
    provider: needs(values.provider, 'Enter who you buy from.'),
    region:
      !gpu && values.pathKind === 'cloud_region' ? needs(values.region, 'Enter the region.') : null,
    currency: /^[A-Z]{3}$/.test(values.currency.trim()) ? null : 'Use three letters, such as USD.',
    input: gpu ? null : needs(values.input, 'Enter the price. An empty price is not zero.'),
    output: gpu ? null : needs(values.output, 'Enter the price. An empty price is not zero.'),
    hourly: gpu ? needs(values.hourly, 'Enter the price. An empty price is not zero.') : null,
    startsOn: needs(values.startsOn, 'Enter a day.'),
    readOn: needs(values.readOn, 'Enter a day.'),
    sourceUrl:
      values.sourceUrl.trim() || values.sourceNote.trim()
        ? null
        : 'Add a link, or name the contract in the note.',
    choice: clash && !values.choice ? 'Choose which price counts.' : null,
    reason: clash && values.choice === 'replace' ? needs(values.reason, 'Write down why.') : null,
  };
}

export function PriceForm(props: {
  from: Price | null;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const [clash, setClash] = useState<Price | null>(null);
  // With another tier the new price keeps it, so that a change of one number does not lose it.
  const longPrompts = props.from?.rates.slice(1) ?? [];
  const form = useForm<Values>({
    initial: start(props.from),
    validate: (values) => check(values, clash),
    onSubmit: async (values) => {
      if (clash && values.choice === 'keep') return props.onCancel();
      const gpu = values.kind === 'gpu';
      try {
        await unwrap(
          engine.POST('/api/v1/pricing/prices', {
            body: {
              item: values.item.trim(),
              path: pathOf(values),
              currency: values.currency.trim(),
              starts_on: values.startsOn,
              read_on: values.readOn,
              source_url: values.sourceUrl.trim() || null,
              source_note: values.sourceNote.trim(),
              rates: gpu
                ? []
                : [
                    {
                      input: values.input.trim(),
                      output: values.output.trim(),
                      cached_input: values.cachedInput.trim() || null,
                      cache_write: values.cacheWrite.trim() || null,
                      over_input_tokens: '0',
                    },
                    ...longPrompts.map((rate) => ({
                      input: typed(rate.input),
                      output: typed(rate.output),
                      cached_input: typed(rate.cached_input) || null,
                      cache_write: typed(rate.cache_write) || null,
                      over_input_tokens: rate.over_input_tokens,
                    })),
                  ],
              hourly: gpu ? values.hourly.trim() : null,
              replace_id: clash ? clash.id : null,
              reason: clash ? values.reason.trim() : '',
            },
          }),
        );
      } catch (error) {
        if (toProblem(error).code !== 'pricing.price_same_day') throw error;
        const { price } = await unwrap(
          engine.GET('/api/v1/pricing/same-day', {
            params: {
              query: {
                item: values.item.trim(),
                path: pathOf(values),
                starts_on: values.startsOn,
                kind: values.kind,
              },
            },
          }),
        );
        if (!price) throw error;
        setClash(price);
        throw { ...toProblem(error), errors: { choice: 'Choose which price counts.' } };
      }
      props.onSaved();
    },
  });
  const { values } = form;
  const question = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (clash) question.current?.querySelector('input')?.focus();
  }, [clash]);
  const gpu = values.kind === 'gpu';

  /** Another item or day has no clash any more, so the question goes away. */
  const place = <K extends 'item' | 'provider' | 'region' | 'startsOn'>(name: K) => {
    const field = form.field(name);
    return {
      ...field,
      onChange: (value: Values[K]) => {
        setClash(null);
        field.onChange(value);
      },
    };
  };

  return (
    <Form form={form} submitLabel="Save price" onCancel={props.onCancel}>
      {!props.from && (
        <RadioField<'token' | 'gpu'>
          label="What do you pay for?"
          inline
          options={[
            { value: 'token', label: 'A model, by tokens' },
            { value: 'gpu', label: 'A GPU, by the hour' },
          ]}
          {...form.field('kind')}
        />
      )}
      <TextField
        label={gpu ? 'GPU' : 'Model'}
        hint={gpu ? 'For example nvidia-h100-sxm5.' : 'Its ID, as the provider writes it.'}
        maxLength={300}
        {...place('item')}
      />
      <div className="nx-row">
        {!gpu && (
          <SelectField<Values['pathKind']>
            label="Way of buying"
            options={WAYS}
            {...form.field('pathKind')}
          />
        )}
        <TextField label="Provider" {...place('provider')} />
        <TextField
          label="Region"
          optional={gpu || values.pathKind !== 'cloud_region'}
          {...place('region')}
        />
        <TextField label="Currency" maxLength={3} {...form.field('currency')} />
      </div>
      {gpu ? (
        <NumberField
          label="Price of one GPU for one hour"
          unit={values.currency}
          {...form.field('hourly')}
        />
      ) : (
        <div className="nx-row">
          <NumberField label="Input, 1M tokens" unit={values.currency} {...form.field('input')} />
          <NumberField label="Output, 1M tokens" unit={values.currency} {...form.field('output')} />
          <NumberField
            label="Cached input, 1M tokens"
            optional
            unit={values.currency}
            {...form.field('cachedInput')}
          />
          <NumberField
            label="Writing to the cache, 1M tokens"
            optional
            unit={values.currency}
            {...form.field('cacheWrite')}
          />
        </div>
      )}
      {longPrompts.length > 0 && (
        <Notice tone="info" title="The prices for long prompts stay as they are.">
          To change them, import a file with one line for each prompt length.
        </Notice>
      )}
      <div className="nx-row">
        <TextField label="Counts from" type="date" {...place('startsOn')} />
        <TextField
          label="Read at its source on"
          type="date"
          max={today()}
          {...form.field('readOn')}
        />
      </div>
      <TextField
        label="Link to the source"
        type="url"
        hint="The page with the price, so that anyone can check it later."
        {...form.field('sourceUrl')}
      />
      <TextField label="Note" optional maxLength={2000} {...form.field('sourceNote')} />
      {clash && (
        <div className="nx-stack" ref={question}>
          <RadioField<'keep' | 'replace'>
            label={`There is already a price that starts on ${formatDate(clash.starts_on)}: ${priceLabel(clash)}. Which one counts?`}
            options={[
              { value: 'keep', label: 'Keep the old price' },
              { value: 'replace', label: 'Use the new price from this day' },
            ]}
            value={values.choice}
            error={form.errors.choice}
            onChange={(value) => form.set('choice', value)}
          />
          {values.choice === 'replace' && (
            <TextField label="Why is the old price wrong?" {...form.field('reason')} />
          )}
        </div>
      )}
    </Form>
  );
}
