/** Several teachers in one distillation: a table that gives a category its own teacher (DST-13). */
import { type Column, DataTable, formatNumber, Notice, SelectField } from '@nexgile/ui';
import type { ModelOption, PromptSet } from './data';

type Category = PromptSet['categories'][number];

export function CategoryTeachers(props: {
  set: PromptSet;
  models: readonly ModelOption[];
  /** The teacher of every prompt that the table does not name. */
  forTheRest: string;
  value: Readonly<Record<string, string>>;
  onChange: (value: Record<string, string>) => void;
  error: string | null;
}) {
  const { set, models, forTheRest, value, onChange, error } = props;
  const others = models.filter((it) => it.id !== forTheRest);
  const main = models.find((it) => it.id === forTheRest);
  const columns: Column<Category>[] = [
    { id: 'name', header: 'Category', cell: (it) => it.name, minWidth: 10, grow: 2 },
    {
      id: 'prompts',
      header: 'Prompts',
      align: 'end',
      minWidth: 6,
      grow: 0,
      cell: (it) => formatNumber(it.prompts),
    },
    {
      id: 'teacher',
      header: 'Teacher',
      minWidth: 16,
      grow: 3,
      cell: (it) => (
        <SelectField
          label={`Teacher for ${it.name}`}
          hideLabel
          options={[
            {
              value: '',
              label: main ? `The same: ${main.name}` : 'The same as for everything else',
            },
            ...others.map((model) => ({
              value: model.id,
              label: model.name,
              ...(model.blocked_reason !== null && { blockedReason: model.blocked_reason }),
            })),
          ]}
          value={others.some((model) => model.id === value[it.name]) ? (value[it.name] ?? '') : ''}
          onChange={(id) => onChange({ ...value, [it.name]: id })}
        />
      ),
    },
  ];
  const chosen = set.categories.filter((it) =>
    others.some((model) => model.id === value[it.name]),
  ).length;
  return (
    <details className="ds-more" open={chosen > 0 || error !== null || undefined}>
      <summary>
        Other teachers for single categories
        {chosen > 0 && ` (${formatNumber(chosen)} of ${formatNumber(set.categories.length)})`}
      </summary>
      {set.categories.length === 0 ? (
        <p className="nx-hint">
          These prompts have no categories, so one teacher takes all of them. A file with a column
          “category” has them.
        </p>
      ) : (
        <>
          <p className="nx-hint">
            A prompt goes to the teacher of its category. The teacher that you chose above takes all
            other prompts, and those without a category. The teachers work one after the other, so
            they never need the memory at the same time.
          </p>
          <div className="ds-categories">
            <DataTable
              label="Teacher of each category"
              layout="fit"
              columns={columns}
              rows={set.categories}
              rowId={(it) => it.name}
            />
          </div>
          {error && (
            <Notice tone="bad" title={error}>
              Give some categories back to the teacher of everything else.
            </Notice>
          )}
        </>
      )}
    </details>
  );
}
