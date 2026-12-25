/** Divide the rows into training and test data, and look for rows that are in both. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  formatShare,
  KeyValueList,
  Notice,
  NumberField,
  parseNumber,
  plural,
  SidePanel,
  StatusLabel,
  TextAreaField,
  useCursorRows,
  useForm,
} from '@nexgile/ui';
import { type FormEvent, useState } from 'react';
import { engine } from '../../app/engine';
import { type Overlap, page, type SplitResult, useAction, type VersionDetails } from './api';
import { question, SIDE, SIDES } from './labels';
import { RowText } from './RowPanel';

function SplitForm(props: { details: VersionDetails; onChanged: () => void }) {
  const { version, split } = props.details;
  const start = split?.shares ?? { train: 80, validation: 10, test: 10 };
  const [shares, setShares] = useState({
    train: String(start.train),
    validation: String(start.validation),
    test: String(start.test),
  });
  const [seed, setSeed] = useState(split ? String(split.seed) : '');
  const [startOver, setStartOver] = useState(false);
  const [preview, setPreview] = useState<SplitResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const action = useAction();

  async function send(previewOnly: boolean) {
    const [train, validation, test] = SIDES.map((side) => parseNumber(shares[side]));
    const chosenSeed = seed.trim() === '' ? null : parseNumber(seed);
    const total = (train ?? 0) + (validation ?? 0) + (test ?? 0);
    if (
      train == null ||
      validation == null ||
      test == null ||
      total !== 100 ||
      ![train, validation, test].every(Number.isInteger)
    ) {
      setError(`Enter three whole numbers that add up to 100. Now they give ${total}.`);
      return;
    }
    if (seed.trim() !== '' && (chosenSeed === null || !Number.isInteger(chosenSeed))) {
      setError('The seed has to be a whole number. Leave it empty to let the app choose one.');
      return;
    }
    setError(null);
    await action.run(async () => {
      const result = await unwrap(
        engine.POST('/api/v1/datasets/versions/{version_id}/split', {
          params: { path: { version_id: version.id } },
          body: {
            shares: { train, validation, test },
            seed: chosenSeed,
            start_over: startOver,
            preview: previewOnly,
          },
        }),
      );
      setPreview(result);
      setSeed(String(result.seed));
      if (!previewOnly) {
        setStartOver(false);
        announce('The rows are split.');
        props.onChanged();
      }
    });
  }

  return (
    <form
      className="nx-stack"
      noValidate
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        void send(false);
      }}
    >
      <div className="ds-shares">
        {SIDES.map((side) => (
          <NumberField
            key={side}
            label={SIDE[side]}
            unit="%"
            value={shares[side]}
            error={side === 'train' ? error : null}
            onChange={(value) => setShares((old) => ({ ...old, [side]: value }))}
          />
        ))}
        <NumberField
          label="Seed"
          optional
          hint="The same seed gives the same split again."
          value={seed}
          onChange={setSeed}
        />
      </div>
      {split && (
        <CheckboxField
          label="Forget the sides that rows have now"
          hint="A test row can then become a training row. Scores of older models can no longer be compared with new ones."
          checked={startOver}
          onChange={setStartOver}
        />
      )}
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        <Button busy={action.busy} onClick={() => void send(true)}>
          Preview
        </Button>
        <Button type="submit" variant="primary" busy={action.busy}>
          Split rows
        </Button>
      </div>
      {preview && (
        <div className="nx-stack" role="status">
          <KeyValueList
            items={[
              ...SIDES.map((side) => ({
                label: SIDE[side],
                value: plural(preview.rows[side] ?? 0, 'row', 'rows'),
              })),
              {
                label: 'Groups that stay together',
                value: formatNumber(preview.groups),
              },
            ]}
          />
          {preview.warnings.map((warning) => (
            <Notice key={warning} tone="warn">
              {warning}
            </Notice>
          ))}
        </div>
      )}
    </form>
  );
}

const overlapColumns: ReadonlyArray<Column<Overlap>> = [
  { id: 'cause', header: 'Cause', cell: (it) => it.explanation, minWidth: 18, grow: 3 },
  {
    id: 'row',
    header: 'Training row',
    cell: (it) => <span dir="auto">{it.row ? question(it.row) : 'no data'}</span>,
    minWidth: 14,
    grow: 3,
  },
  {
    id: 'test',
    header: 'Test side',
    cell: (it) =>
      it.test_row ? <span dir="auto">{question(it.test_row)}</span> : 'A case of a test set',
    minWidth: 12,
    grow: 2,
  },
  {
    id: 'similarity',
    header: 'Alike',
    cell: (it) => formatShare(it.similarity),
    align: 'end',
    minWidth: 5,
  },
  {
    id: 'state',
    header: 'State',
    cell: (it) =>
      it.kept_reason === null ? (
        <StatusLabel tone="bad">Open</StatusLabel>
      ) : (
        <StatusLabel tone="warn">Kept on purpose</StatusLabel>
      ),
    minWidth: 9,
  },
];

function KeepReason(props: {
  versionId: string;
  numbers: number[];
  onSaved: () => void;
  onCancel: () => void;
}) {
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/datasets/versions/{version_id}/overlaps/keep', {
          params: { path: { version_id: props.versionId } },
          body: { reason: values.reason.trim(), numbers: props.numbers },
        }),
      );
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Keep overlaps" onCancel={props.onCancel}>
      <Notice tone="warn">
        The test score will look better than it is. The evidence pack shows your reason.
      </Notice>
      <TextAreaField label="Reason" maxLength={2000} {...form.field('reason')} />
    </Form>
  );
}

export function SplitTab(props: { details: VersionDetails; onChanged: () => void }) {
  const { version, overlap, kept_overlap_reasons: reasons } = props.details;
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [open, setOpen] = useState<Overlap | null>(null);
  const [keeping, setKeeping] = useState(false);
  const [changes, setChanges] = useState(0);
  const action = useAction();
  const rows = useCursorRows<Overlap>(
    ({ cursor, limit, signal }) =>
      page(
        engine.GET('/api/v1/datasets/versions/{version_id}/overlaps', {
          params: { path: { version_id: version.id }, query: { cursor, limit } },
          signal,
        }),
      ),
    [version.id, changes, overlap.checked_at],
  );
  const changed = () => {
    setSelected(new Set());
    setChanges((old) => old + 1);
    props.onChanged();
  };
  const numbers = [...selected].map(Number);
  const path = { params: { path: { version_id: version.id } } };

  return (
    <div className="nx-stack">
      <Card title="Split by document">
        <div className="nx-stack">
          <p>
            Rows of one document, of its copies, and rows that ask nearly the same question always
            stay on one side.
          </p>
          <KeyValueList
            items={SIDES.map((side) => ({
              label: SIDE[side],
              value: plural(version.rows_by_split[side] ?? 0, 'row', 'rows'),
            }))}
          />
          {version.state === 'draft' ? (
            <SplitForm details={props.details} onChanged={changed} />
          ) : (
            props.details.split && <p>Seed: {props.details.split.seed}</p>
          )}
        </div>
      </Card>
      <Card
        title="Overlap between training and test data"
        actions={
          <Button
            icon="refresh"
            busy={action.busy}
            onClick={() =>
              void action
                .run(() =>
                  unwrap(
                    engine.POST('/api/v1/datasets/versions/{version_id}/overlaps/check', path),
                  ),
                )
                .then((done) => done && changed())
            }
          >
            Check again
          </Button>
        }
      >
        <div className="nx-stack">
          {overlap.checked_at === null ? (
            <Notice tone="info">This version has not been checked yet.</Notice>
          ) : overlap.out_of_date ? (
            <Notice tone="warn" title="Rows or a test set changed after this check">
              Check again to see whether the training data holds its questions.
            </Notice>
          ) : overlap.open > 0 ? (
            <Notice
              tone="bad"
              title={`${plural(overlap.open, 'overlap is', 'overlaps are')} open.`}
            >
              The test score would look better than it is, so this version cannot be frozen or
              trained on. Split the rows again, leave some out, or give a reason to keep them.
            </Notice>
          ) : (
            <Notice tone="good" title="No open overlap">
              {plural(overlap.rows_checked, 'row', 'rows')} and{' '}
              {plural(overlap.cases_checked, 'case', 'cases')} from test sets were compared on{' '}
              {formatDateTime(overlap.checked_at)}.
            </Notice>
          )}
          {!overlap.complete && (
            <Notice tone="warn" title="Not every pair was compared">
              Very many questions follow the same pattern, so near copies may be missing here. Rows
              with the same text, passage or document were all compared.
            </Notice>
          )}
          {reasons.length > 0 && (
            <Notice tone="warn" title="Overlaps were kept on purpose">
              <ul>
                {reasons.map((reason) => (
                  <li key={reason} dir="auto">
                    {reason}
                  </li>
                ))}
              </ul>
            </Notice>
          )}
          {action.problem && <ErrorState problem={action.problem} compact />}
          {overlap.found > 0 && (
            <DataTable
              label="Overlaps"
              columns={overlapColumns}
              rows={rows}
              rowId={(it) => String(it.number)}
              onOpenRow={setOpen}
              selected={selected}
              onSelectedChange={setSelected}
              selectionActions={
                <>
                  <Button size="small" onClick={() => setKeeping(true)}>
                    Keep with a reason
                  </Button>
                  <Button
                    size="small"
                    busy={action.busy}
                    onClick={() =>
                      void action
                        .run(() =>
                          unwrap(
                            engine.POST('/api/v1/datasets/versions/{version_id}/overlaps/reopen', {
                              ...path,
                              body: { numbers },
                            }),
                          ),
                        )
                        .then((done) => done && changed())
                    }
                  >
                    Open again
                  </Button>
                </>
              }
              whenEmpty={<EmptyState title="No overlap" />}
            />
          )}
        </div>
      </Card>
      <SidePanel open={open !== null} title="Overlap" onClose={() => setOpen(null)}>
        {open && (
          <div className="nx-stack">
            <p>{open.explanation}</p>
            {open.kept_reason && (
              <Notice tone="warn" title={`Kept by ${open.kept_by ?? 'a user'}`}>
                {open.kept_reason}
              </Notice>
            )}
            <Card title="Training row">
              {open.row ? <RowText row={open.row} /> : <p>This row is not there any more.</p>}
            </Card>
            <Card title="Test side">
              {open.test_row ? (
                <RowText row={open.test_row} />
              ) : (
                <p>
                  A case of a test set. Its text can be seen only there, and not at all when the
                  case is blind.
                </p>
              )}
            </Card>
          </div>
        )}
      </SidePanel>
      <Dialog
        open={keeping}
        title={`Keep ${plural(numbers.length, 'overlap', 'overlaps')}?`}
        onClose={() => setKeeping(false)}
      >
        <KeepReason
          versionId={version.id}
          numbers={numbers}
          onCancel={() => setKeeping(false)}
          onSaved={() => {
            setKeeping(false);
            changed();
          }}
        />
      </Dialog>
    </div>
  );
}
