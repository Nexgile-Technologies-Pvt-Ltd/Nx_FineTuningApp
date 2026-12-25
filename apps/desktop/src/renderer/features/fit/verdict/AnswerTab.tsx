/** The answer of the fit check, the questions behind it, and every earlier answer. */
import { Card, type Column, DataTable, formatDateTime, Notice, SidePanel } from '@nexgile/ui';
import { type ComponentProps, useState } from 'react';
import type { Line } from '../WithLine';
import { LimitsCard } from './LimitsCard';
import { Questions } from './Questions';
import { SaveVerdict } from './SaveVerdict';
import { VerdictView } from './VerdictView';
import { VERDICTS, type Verdict } from './words';

export function AnswerTab(props: {
  line: Line;
  projectId: string;
  verdicts: Verdict[];
  /** For the place of the questions, so that a button can lead there. */
  questions: ComponentProps<'div'>;
  onDecided: () => void;
  onChanged: () => void;
}) {
  const { line, projectId, verdicts, questions, onDecided, onChanged } = props;
  const [latest, ...earlier] = verdicts;
  return (
    <div className="nx-stack">
      {latest && latest.changed_since.length > 0 && (
        <Notice tone="warn" title="This answer is out of date">
          <ul>
            {latest.changed_since.map((it) => (
              <li key={it}>{it}</li>
            ))}
          </ul>
          Check again below.
        </Notice>
      )}
      {latest && <VerdictView verdict={latest} />}
      <div {...questions}>
        <Questions line={line} isFirst={!latest} onDecided={onDecided} />
      </div>
      <LimitsCard projectId={projectId} onChanged={onChanged} />
      <Earlier line={line} verdicts={earlier} />
    </div>
  );
}

const COLUMNS: ReadonlyArray<Column<Verdict>> = [
  { id: 'decided', header: 'Decided', cell: (it) => formatDateTime(it.decided_at) },
  { id: 'verdict', header: 'Answer', cell: (it) => VERDICTS[it.verdict] },
  { id: 'rule', header: 'The rule that decided', grow: 2, cell: (it) => it.decided_by.title },
  { id: 'why', header: 'Why', grow: 3, cell: (it) => it.decided_by.detail },
];

function Earlier({ line, verdicts }: { line: Line; verdicts: Verdict[] }) {
  const [opened, setOpened] = useState<Verdict | null>(null);
  if (verdicts.length === 0) return null;
  return (
    <Card title="Earlier answers">
      <p>An answer cannot be deleted. Only a newer one can take its place.</p>
      <DataTable
        label="Earlier answers"
        layout="fit"
        columns={COLUMNS}
        rows={verdicts}
        rowId={(it) => it.id}
        onOpenRow={setOpened}
      />
      <SidePanel
        open={opened !== null}
        size="large"
        title={opened ? `Answer of ${formatDateTime(opened.decided_at)}` : ''}
        onClose={() => setOpened(null)}
      >
        {opened && (
          <div className="nx-stack">
            <p>{opened.headline}</p>
            <div>
              <SaveVerdict line={line} verdict={opened} />
            </div>
            <VerdictView verdict={opened} />
          </div>
        )}
      </SidePanel>
    </Card>
  );
}
