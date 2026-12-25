/** What the work cost before a tuned model took it over. Frozen with its date, for audits (FIT-7). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  Form,
  formatCompact,
  formatDate,
  formatDateTime,
  formatMoney,
  formatShare,
  KeyValueList,
  Notice,
  SidePanel,
  TextAreaField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { money } from '../estimate/ResultView';
import type { Line } from '../WithLine';
import type { Baseline } from './words';

type Content = Schemas['FitBaselineContent'];

export function Baselines(props: {
  line: Line;
  baselines: Schemas['FitBaselines'];
  onFrozen: () => void;
}) {
  const { line, baselines, onFrozen } = props;
  const [open, setOpen] = useState(false);
  const [opened, setOpened] = useState<Baseline | null>(null);
  const [newest, ...earlier] = baselines.items;
  const { proposal } = baselines;
  const blocked = line.is_archived
    ? 'This model line is archived. Restore it first.'
    : proposal
      ? null
      : `${baselines.why_not} ${baselines.next_step}`;
  return (
    <Card
      title="Cost baseline"
      actions={
        <Button blockedReason={blocked} onClick={() => setOpen(true)}>
          {newest ? 'Freeze a newer baseline' : 'Freeze the baseline'}
        </Button>
      }
    >
      <p>
        What this work costs before a tuned model does it. Savings are measured against the newest
        baseline. Nobody can change a frozen one, not even you.
      </p>
      {newest ? (
        <BaselineView baseline={newest} />
      ) : (
        <p>Nothing is frozen yet, so no saving can be reported for this model line.</p>
      )}
      {earlier.length > 0 && (
        <DataTable
          label="Earlier baselines"
          layout="fit"
          columns={COLUMNS}
          rows={earlier}
          rowId={(it) => it.id}
          onOpenRow={setOpened}
        />
      )}
      <SidePanel
        open={opened !== null}
        title={opened ? `Baseline ${opened.number}` : ''}
        onClose={() => setOpened(null)}
      >
        {opened && <BaselineView baseline={opened} />}
      </SidePanel>
      {open && proposal && (
        <FreezeDialog
          lineId={line.id}
          content={proposal}
          isFirst={!newest}
          onClose={() => setOpen(false)}
          onDone={() => {
            setOpen(false);
            onFrozen();
          }}
        />
      )}
    </Card>
  );
}

const COLUMNS: ReadonlyArray<Column<Baseline>> = [
  { id: 'number', header: 'Earlier baseline', cell: (it) => `Baseline ${it.number}` },
  { id: 'at', header: 'Frozen', cell: (it) => formatDateTime(it.frozen_at) },
  { id: 'cost', header: 'A month', align: 'end', cell: (it) => money(it.content.cost_per_month) },
  { id: 'reason', header: 'Why it was added', grow: 3, cell: (it) => it.reason || 'The first one' },
];

function BaselineView({ baseline }: { baseline: Baseline }) {
  return (
    <div className="nx-stack">
      <p>
        <strong>
          Baseline {baseline.number}, frozen on {formatDateTime(baseline.frozen_at)} by{' '}
          {baseline.frozen_by}.
        </strong>{' '}
        {baseline.reason}
      </p>
      <ContentView content={baseline.content} />
      {baseline.notes.length > 0 && (
        <Notice tone="info" title="What is different today">
          {baseline.notes.map((it) => (
            <p key={it}>{it}</p>
          ))}
        </Notice>
      )}
    </div>
  );
}

function ContentView({ content }: { content: Content }) {
  const { price, currency } = content;
  const rate = (micros: string) => formatMoney(Number(micros), currency);
  const input = Number(content.input_share);
  const cached = Number(content.cached_share_of_input);
  return (
    <KeyValueList
      items={[
        { label: 'Cost a month', value: <strong>{money(content.cost_per_month)}</strong> },
        { label: 'Model', value: `${content.replaces.model}, ${content.replaces.path}` },
        {
          label: 'Tokens a month',
          value: `${formatCompact(Number(content.volume))}. ${content.volume_note}.`,
        },
        {
          label: 'Mix of tokens',
          value: `${formatShare(input)} input, ${formatShare(1 - input)} output. ${formatShare(cached)} of the input is cached.`,
        },
        {
          label: 'Price for 1M tokens',
          value: (
            <>
              {rate(content.input_micros)} input,{' '}
              {content.cached_input_micros === null
                ? 'no price for cached input'
                : `${rate(content.cached_input_micros)} cached input`}
              , {rate(content.output_micros)} output. This mix costs {money(price.amount)}.{' '}
              {price.source_url && (
                <a href={price.source_url} target="_blank" rel="noreferrer">
                  Source, read on {formatDate(price.read_on)}
                </a>
              )}
            </>
          ),
        },
      ]}
    />
  );
}

function FreezeDialog(props: {
  lineId: string;
  content: Content;
  isFirst: boolean;
  onClose: () => void;
  onDone: () => void;
}) {
  const { lineId, content, isFirst, onClose, onDone } = props;
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({
      reason:
        isFirst || values.reason.trim() ? null : 'Write what has changed since the last baseline.',
    }),
    onSubmit: async ({ reason }) => {
      await unwrap(
        engine.POST('/api/v1/fit/baselines', { body: { line_id: lineId, reason: reason.trim() } }),
      );
      onDone();
    },
  });
  return (
    <Dialog
      open
      title={isFirst ? 'Freeze the baseline' : 'Freeze a newer baseline'}
      onClose={onClose}
    >
      <Form form={form} submitLabel="Freeze it for good" onCancel={onClose}>
        <p>
          It takes the volume and the mix of tokens from the newest estimate, and the price of
          today. Nobody can change or delete it later.
        </p>
        <ContentView content={content} />
        <TextAreaField
          label={isFirst ? 'Note' : 'Why a newer one is needed'}
          hint={
            isFirst
              ? 'Leave it empty if there is nothing to add.'
              : 'From now on savings are measured against this one. The older ones stay in the list.'
          }
          {...form.field('reason')}
          rows={2}
          maxLength={2000}
        />
      </Form>
    </Dialog>
  );
}
