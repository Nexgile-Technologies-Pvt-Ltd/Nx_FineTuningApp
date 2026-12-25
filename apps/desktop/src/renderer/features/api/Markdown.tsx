/** Shows our own guide. It knows only the marks that the guide uses, see `Markdown.test.tsx`. */
import { CodeView, DataTable } from '@nexgile/ui';
import { Fragment, type ReactNode } from 'react';
import { Link } from 'react-router';

export type Block =
  | { kind: 'heading'; level: 1 | 2; text: string }
  | { kind: 'text'; text: string }
  | { kind: 'list'; items: string[] }
  | { kind: 'steps'; items: string[] }
  | { kind: 'code'; language: string; text: string }
  | { kind: 'table'; head: string[]; rows: string[][] };

export function blocksOf(text: string): Block[] {
  const blocks: Block[] = [];
  // A block of code can hold empty lines. Everything else ends with one.
  for (const part of text.split(/^(```\w*\n[\s\S]*?^```)$/m)) {
    if (part.startsWith('```')) {
      const [first = ''] = part.split('\n', 1);
      const language = first.slice(3);
      blocks.push({ kind: 'code', language, text: part.slice(first.length + 1, -4) });
      continue;
    }
    for (const paragraph of part.split(/\n{2,}/)) {
      const lines = paragraph.trim().split('\n');
      const first = lines[0] ?? '';
      const heading = /^(#{1,2}) (.*)$/.exec(first);
      if (!first) continue;
      if (heading) {
        const level = heading[1]?.length === 1 ? 1 : 2;
        blocks.push({ kind: 'heading', level, text: heading[2] ?? '' });
      } else if (lines.every((line) => line.startsWith('- '))) {
        blocks.push({ kind: 'list', items: lines.map((line) => line.slice(2)) });
      } else if (lines.every((line) => /^\d+\. /.test(line))) {
        blocks.push({ kind: 'steps', items: lines.map((line) => line.replace(/^\d+\. /, '')) });
      } else if (lines.every((line) => line.startsWith('|'))) {
        const [head = [], , ...rows] = lines.map(cellsOf);
        blocks.push({ kind: 'table', head, rows });
      } else {
        blocks.push({ kind: 'text', text: lines.join(' ') });
      }
    }
  }
  return blocks;
}

const cellsOf = (line: string) =>
  line
    .slice(1, -1)
    .split('|')
    .map((cell) => cell.trim());

const INLINE = /(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\([^)]+\))/;

function inline(text: string): ReactNode {
  return text.split(INLINE).map((part, index) => {
    const key = `${index}`;
    if (part.startsWith('`')) return <code key={key}>{part.slice(1, -1)}</code>;
    if (part.startsWith('**')) return <strong key={key}>{part.slice(2, -2)}</strong>;
    const link = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(part);
    if (!link) return <Fragment key={key}>{part}</Fragment>;
    const [, words, target = ''] = link;
    if (target.startsWith('https://')) {
      return (
        <a key={key} href={target} target="_blank" rel="noreferrer">
          {words}
        </a>
      );
    }
    const known = /^[\w./-]+\.(md|py|txt|jsonl)$/.test(target);
    // A folder has no page of its own, so its name stays plain text.
    return known ? (
      <Link key={key} to={`/api/guide/${encodeURIComponent(target)}`}>
        {words}
      </Link>
    ) : (
      <Fragment key={key}>{words}</Fragment>
    );
  });
}

const LANGUAGES: Record<string, string> = { python: 'Python', json: 'JSON' };

/** The title is not shown, because the page has it already. */
export function Markdown({ text }: { text: string }) {
  let title = '';
  return blocksOf(text).map((block, index) => {
    const key = `${index}`;
    switch (block.kind) {
      case 'heading':
        title = block.text;
        return block.level === 1 ? null : <h2 key={key}>{inline(block.text)}</h2>;
      case 'text':
        return <p key={key}>{inline(block.text)}</p>;
      case 'list':
        return (
          <ul key={key}>
            {block.items.map((item) => (
              <li key={item}>{inline(item)}</li>
            ))}
          </ul>
        );
      case 'steps':
        return (
          <ol key={key}>
            {block.items.map((item) => (
              <li key={item}>{inline(item)}</li>
            ))}
          </ol>
        );
      case 'code':
        return (
          <CodeView key={key} label={LANGUAGES[block.language] ?? 'Commands'} text={block.text} />
        );
      case 'table':
        return (
          <DataTable
            key={key}
            label={title}
            layout="fit"
            rows={block.rows}
            rowId={(row) => row.join('|')}
            columns={block.head.map((header, column) => ({
              id: header,
              header,
              cell: (row: string[]) => inline(row[column] ?? ''),
            }))}
          />
        );
    }
  });
}
