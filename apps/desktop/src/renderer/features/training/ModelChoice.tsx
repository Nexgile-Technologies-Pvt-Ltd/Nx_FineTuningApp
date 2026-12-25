/** The list of base models to choose the candidates from. */
import { CheckboxField, formatBytes, formatCompact, Icon, SearchField } from '@nexgile/ui';
import { useId, useState } from 'react';
import { MOST_CANDIDATES } from './choices';
import { big, type ModelOption } from './data';

/** With more models than this, a search box helps (proposed). */
const MANY = 12;

function about(model: ModelOption): string {
  const size = big(model.weights[0]?.weights_bytes);
  return [
    model.parameters === null
      ? 'size not known'
      : `${formatCompact(big(model.parameters))} parameters`,
    ...(size === null ? [] : [`${formatBytes(size)} in 16 bits`]),
    model.here ? 'on this computer' : 'not on this computer yet',
  ].join(', ');
}

export function ModelChoice(props: {
  models: readonly ModelOption[];
  chosen: readonly string[];
  /** The chosen target is a Mac, and not every type of model works there. */
  usesMlx: boolean;
  onChange: (chosen: readonly string[]) => void;
  error: string | null;
}) {
  const { models, chosen, onChange, error } = props;
  const id = useId();
  const [search, setSearch] = useState('');
  const full = chosen.length >= MOST_CANDIDATES;
  const words = search.trim().toLowerCase();
  const shown = models.filter(
    (model) => chosen.includes(model.id) || model.name.toLowerCase().includes(words),
  );
  return (
    <fieldset className="nx-field nx-fieldset" aria-describedby={error ? `${id}-error` : undefined}>
      <legend className="nx-label">Candidates</legend>
      <div className="nx-hint">
        One to {MOST_CANDIDATES} base models. Each one trains on the same data, so that you can
        compare them. {chosen.length} chosen.
      </div>
      {models.length > MANY && (
        <SearchField
          label="Search models"
          placeholder="Search models"
          value={search}
          onChange={setSearch}
        />
      )}
      <ul className="tr-models" tabIndex={-1} aria-invalid={error ? true : undefined}>
        {shown.map((model) => {
          const isChosen = chosen.includes(model.id);
          const blocked =
            model.blocked_reason ??
            (props.usesMlx ? model.mlx_reason : null) ??
            (full && !isChosen ? `You have chosen ${MOST_CANDIDATES} already.` : null);
          return (
            <li key={model.id}>
              {blocked && !isChosen ? (
                <div className="tr-model-off">
                  <span>
                    <Icon name="stateOff" /> {model.name}
                  </span>
                  <div className="nx-hint">{blocked}</div>
                </div>
              ) : (
                <CheckboxField
                  label={model.name}
                  hint={about(model)}
                  error={isChosen ? blocked : null}
                  checked={isChosen}
                  onChange={(on) =>
                    onChange(on ? [...chosen, model.id] : chosen.filter((it) => it !== model.id))
                  }
                />
              )}
            </li>
          );
        })}
      </ul>
      {error && (
        <div className="nx-field-error" id={`${id}-error`}>
          <Icon name="stateBad" />
          <span>{error}</span>
        </div>
      )}
    </fieldset>
  );
}
