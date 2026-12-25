/** The chart of chunk sizes, for a preview and for a finished set. */
import { type Column, DataTable, formatNumber, formatShare, plural } from '@nexgile/ui';
import { defineChart, type OpenedMark } from '@nexgile/ui/charts';
import { ChunkTable } from './ChunkList';
import type { Preview, Sizes } from './words';

export interface SizeData {
  sizes: Sizes;
  /** The largest size that the user chose. */
  size: number;
  name: string;
  /** For a preview, the documents that were cut. */
  preview?: Preview;
  /** For a finished set, where to find its chunks. */
  set?: { projectId: string; id: string; finishedAt: string };
}

type PreviewDocument = Preview['documents'][number];

function barOf(data: SizeData, index: number) {
  return data.sizes.bars[index] ?? { first: 0, last: 0, chunks: 0 };
}

export const sizeChart = defineChart<SizeData>({
  id: 'chunk-sizes',
  question: 'Do the chunks have a useful size?',
  headline: ({ sizes, size }) => {
    const small = sizes.bars
      .filter((bar) => bar.last <= size / 5)
      .reduce((sum, bar) => sum + bar.chunks, 0);
    if (small > sizes.chunks / 2)
      return {
        finding: `${formatNumber(small)} of ${plural(sizes.chunks, 'chunk is', 'chunks are')} smaller than a fifth of the size you chose (${formatShare(small / sizes.chunks)})`,
        action: 'Cut by size when the model should see more text at once.',
        tone: 'warn',
      };
    return {
      finding: `Half of the ${plural(sizes.chunks, 'chunk', 'chunks')} have ${formatNumber(sizes.median)} tokens or less, and the largest has ${formatNumber(sizes.largest)}`,
      action: null,
      tone: 'info',
    };
  },
  source: ({ name, sizes, preview, set }) => ({
    name: `${name}. Tokens are estimated from the letters`,
    datasetVersion: null,
    timeRange: set ? { from: set.finishedAt, to: set.finishedAt } : null,
    sampleSize: sizes.chunks,
    unit: ['chunk', 'chunks'],
    ...(preview
      ? {
          sampleNote: `A sample of ${formatNumber(preview.documents.length)} of ${plural(preview.usable, 'document', 'documents')}`,
        }
      : {}),
  }),
  plot: ({ sizes }) => ({
    kind: 'bar',
    x: { label: 'Size in tokens', kind: 'category' },
    y: { label: 'Chunks', kind: 'number' },
    series: [
      {
        id: 'chunks',
        name: 'Chunks',
        marks: sizes.bars.map((bar) => ({
          x: `${formatNumber(bar.first)}–${formatNumber(bar.last)}`,
          y: bar.chunks,
        })),
      },
    ],
  }),
  behind: ({ index }: OpenedMark, data) => {
    const bar = barOf(data, index);
    if (data.set)
      return (
        <ChunkTable
          projectId={data.set.projectId}
          filter={{ chunk_set_id: data.set.id, first_size: bar.first, last_size: bar.last }}
        />
      );
    return <PreviewRows documents={data.preview?.documents ?? []} {...bar} />;
  },
});

function PreviewRows(props: { documents: PreviewDocument[]; first: number; last: number }) {
  const { documents, first, last } = props;
  const count = (row: PreviewDocument) =>
    row.sizes.filter((size) => size >= first && size <= last).length;
  const columns: Array<Column<PreviewDocument>> = [
    { id: 'name', header: 'Document', cell: (row) => row.name, grow: 3 },
    {
      id: 'chunks',
      header: 'Chunks of this size',
      cell: (row) => formatNumber(count(row)),
      sortValue: count,
      align: 'end',
    },
  ];
  return (
    <DataTable
      label="Documents with chunks of this size"
      columns={columns}
      rows={documents.filter((row) => count(row) > 0)}
      rowId={(row) => row.id}
      layout="fit"
    />
  );
}
