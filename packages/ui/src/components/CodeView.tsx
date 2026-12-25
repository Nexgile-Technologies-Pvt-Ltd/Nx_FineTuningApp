import { useMemo, useState, type ReactNode } from 'react';

import { cx } from '../lib/cx';
import { announce } from '../lib/announce';
import { diffLines, type DiffLine } from '../lib/diff';
import { formatNumber, plural } from '../lib/format';
import { Button } from './Button';

function CopyButton(props: { text: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
  async function copy() {
    try {
      await navigator.clipboard.writeText(props.text);
      setState('copied');
      announce('Copied.');
    } catch {
      setState('failed');
      announce('Could not copy. Select the text and copy it with the keyboard.', 'assertive');
    }
    setTimeout(() => setState('idle'), 2500);
  }
  return (
    <Button size="small" variant="quiet" icon="copy" onClick={() => void copy()}>
      {state === 'copied' ? 'Copied' : state === 'failed' ? 'Could not copy' : 'Copy'}
    </Button>
  );
}

function Frame(props: { label: string; summary?: ReactNode; copy?: string; children: ReactNode }) {
  return (
    <figure className="nx-code" aria-label={props.label}>
      <figcaption className="nx-code-head">
        <span>
          {props.label}
          {props.summary && <span className="nx-code-summary"> {props.summary}</span>}
        </span>
        {props.copy !== undefined && <CopyButton text={props.copy} />}
      </figcaption>
      {/* The arrow keys scroll it once it has the focus. */}
      <div
        className="nx-code-scroll"
        tabIndex={0}
        role="group"
        aria-label={`Text of ${props.label}`}
      >
        {props.children}
      </div>
    </figure>
  );
}

export interface CodeViewProps {
  /** What it is: "Run file". */
  label: string;
  text: string;
  /** Long lines are wrapped. Turn it off for tables made of spaces. */
  wrap?: boolean;
}

/** Text is always shown as text. Markup inside it does nothing. */
export function CodeView({ label, text, wrap = true }: CodeViewProps) {
  const lines = useMemo(() => text.replace(/\r\n?/g, '\n').replace(/\n$/, '').split('\n'), [text]);
  return (
    <Frame label={label} summary={plural(lines.length, 'line', 'lines')} copy={text}>
      <pre className={cx('nx-code-lines', wrap && 'nx-code-wrap')}>
        {lines.map((line, index) => (
          <span key={index} className="nx-code-line-row">
            <span className="nx-code-number" aria-hidden="true">
              {index + 1}
            </span>
            <code>{line || '\u200b'}</code>
          </span>
        ))}
      </pre>
    </Frame>
  );
}

const SIGN: Record<DiffLine['kind'], string> = { same: ' ', added: '+', removed: '−' };
const WORD: Record<DiffLine['kind'], string> = {
  same: '',
  added: 'Added: ',
  removed: 'Removed: ',
};

export interface DiffViewProps {
  label: string;
  before: string;
  after: string;
  beforeLabel?: string;
  afterLabel?: string;
  /** How many unchanged lines stay around a change. */
  context?: number;
}

type Block = { kind: 'lines'; lines: DiffLine[] } | { kind: 'hidden'; lines: DiffLine[] };

function fold(lines: readonly DiffLine[], context: number): Block[] {
  const near = new Uint8Array(lines.length);
  lines.forEach((line, index) => {
    if (line.kind === 'same') return;
    const to = Math.min(lines.length - 1, index + context);
    for (let i = Math.max(0, index - context); i <= to; i += 1) near[i] = 1;
  });
  const blocks: Block[] = [];
  lines.forEach((line, index) => {
    const kind = near[index] ? 'lines' : 'hidden';
    const block = blocks.at(-1);
    if (block?.kind === kind) block.lines.push(line);
    else blocks.push({ kind, lines: [line] });
  });
  return blocks;
}

/** What changed between two texts, line by line, with a sign as well as a colour. */
export function DiffView(props: DiffViewProps) {
  const { label, before, after, beforeLabel = 'before', afterLabel = 'after', context = 3 } = props;
  const lines = useMemo(() => diffLines(before, after), [before, after]);
  const blocks = useMemo(() => fold(lines, context), [lines, context]);
  const [open, setOpen] = useState<ReadonlySet<number>>(new Set());
  const added = lines.filter((line) => line.kind === 'added').length;
  const removed = lines.filter((line) => line.kind === 'removed').length;

  return (
    <Frame
      label={label}
      summary={
        added + removed === 0
          ? `No difference between ${beforeLabel} and ${afterLabel}`
          : `From ${beforeLabel} to ${afterLabel}: ${formatNumber(added)} added, ${formatNumber(removed)} removed`
      }
    >
      <div className="nx-code-lines nx-code-wrap nx-diff">
        {blocks.map((block, index) =>
          block.kind === 'hidden' && !open.has(index) ? (
            <div key={index} className="nx-diff-hidden">
              <Button
                size="small"
                variant="quiet"
                onClick={() => setOpen((old) => new Set(old).add(index))}
              >
                Show {plural(block.lines.length, 'unchanged line', 'unchanged lines')}
              </Button>
            </div>
          ) : (
            block.lines.map((line, position) => (
              <div
                key={`${index}-${position}`}
                className={cx('nx-code-line-row', `nx-diff-${line.kind}`)}
              >
                <span className="nx-code-number" aria-hidden="true">
                  {line.before ?? ''}
                </span>
                <span className="nx-code-number" aria-hidden="true">
                  {line.after ?? ''}
                </span>
                <span className="nx-diff-sign" aria-hidden="true">
                  {SIGN[line.kind]}
                </span>
                <code>
                  {WORD[line.kind] && <span className="nx-sr">{WORD[line.kind]}</span>}
                  {line.text || '\u200b'}
                </code>
              </div>
            ))
          ),
        )}
      </div>
    </Frame>
  );
}
