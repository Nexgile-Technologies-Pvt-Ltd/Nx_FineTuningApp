/** Choose one model from the catalogue, with its licence, its size and where it runs. */
import { RadioField, SearchField } from '@nexgile/ui';
import { useState } from 'react';
import type { ModelOption } from './data';
import { aboutModel, whereItRuns } from './words';

/** With more models than this, a search box helps (proposed). */
const MANY = 8;

/** What can be chosen comes first. The engine has put the rest in order. */
function inOrder(models: readonly ModelOption[], chosen: string): ModelOption[] {
  const rank = (model: ModelOption) =>
    model.id === chosen ? 0 : model.blocked_reason === null ? 1 : 2;
  return [...models].sort((a, b) => rank(a) - rank(b));
}

export function ModelPicker(props: {
  label: string;
  hint: string;
  models: readonly ModelOption[];
  value: string;
  onChange: (id: string) => void;
  error: string | null;
}) {
  const { label, models, value } = props;
  const [search, setSearch] = useState('');
  // The order is made once, so that a choice does not move under the pointer.
  const [order] = useState(() => inOrder(models, value).map((model) => model.id));
  const byId = new Map(models.map((model) => [model.id, model]));
  const words = search.trim().toLowerCase();
  const shown = order
    .map((id) => byId.get(id))
    .filter((model) => model !== undefined)
    .filter((model) => model.id === value || model.name.toLowerCase().includes(words));
  return (
    <div className="ds-models nx-stack">
      {models.length > MANY && (
        <SearchField
          label={`Search in ${label.toLowerCase()}`}
          placeholder="Search by name"
          value={search}
          onChange={setSearch}
        />
      )}
      <RadioField
        label={label}
        hint={props.hint}
        value={value}
        onChange={props.onChange}
        error={props.error}
        options={shown.map((model) => ({
          value: model.id,
          label: model.name,
          hint: (
            <span className="ds-model-facts">
              {aboutModel(model)}
              {whereItRuns(model)}
              {!model.files_here && model.place !== 'connection' && 'Has to be downloaded first'}
            </span>
          ),
          ...(model.blocked_reason !== null && {
            blockedReason: `${model.blocked_reason} ${model.blocked_next_step ?? ''}`.trim(),
          }),
        }))}
      />
    </div>
  );
}
