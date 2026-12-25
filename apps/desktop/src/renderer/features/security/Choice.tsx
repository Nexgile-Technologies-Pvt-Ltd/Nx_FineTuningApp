/** A list that a text makes shorter, for people and things of which there can be thousands. */
import { unwrap } from '@nexgile/api-client';
import { Load, SelectField, TextField, useRequest } from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';

type Found = Array<{ value: string; label: string }>;
export type Find = { key: string; run: (text: string, signal: AbortSignal) => Promise<Found> };

export const people: Find = {
  key: 'people',
  run: async (text, signal) => {
    const params = { query: { search: text } };
    const found = await unwrap(engine.GET('/api/v1/security/people', { params, signal }));
    return found.people.map((one) => ({ value: one.id, label: one.name }));
  },
};

export function Choice(props: {
  label: string;
  find: Find;
  value: string;
  onChange: (value: string) => void;
  error?: string | null;
}) {
  const { label, find, ...field } = props;
  const [text, setText] = useState('');
  const found = useRequest((signal) => find.run(text.trim(), signal), [find.key, text.trim()]);
  return (
    <>
      <TextField
        label={`Find the ${label.toLowerCase()}`}
        optional
        hint="A part of the name. The list shows the first 20."
        value={text}
        onChange={(value) => {
          setText(value);
          field.onChange('');
        }}
      />
      <Load state={found} loadingLabel="Searching">
        {(options) =>
          options.length > 0 ? (
            <SelectField
              label={label}
              placeholder={`Choose a ${label.toLowerCase()}`}
              options={options}
              {...field}
            />
          ) : (
            <p role="status">Nothing has this in its name.</p>
          )
        }
      </Load>
    </>
  );
}
