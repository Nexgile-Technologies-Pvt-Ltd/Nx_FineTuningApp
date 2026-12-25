/** The cases of two tests beside each other: what each of the two models made of a question. */
import { unwrap } from '@nexgile/api-client';
import {
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  Load,
  plural,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useMemo } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { type PairedCase, pairCases, type RunCaseEntry } from './data';

const PAGE = 200;
/** So many cases of a test are read. A larger test set says that there are more. */
const MOST = 2000;

interface Found {
  entries: RunCaseEntry[];
  hidden: number;
  isCut: boolean;
}

async function casesOf(runId: string, slice: string | null, signal: AbortSignal): Promise<Found> {
  const entries: RunCaseEntry[] = [];
  let cursor: string | null = null;
  let hidden = 0;
  do {
    const page: { items: RunCaseEntry[]; next_cursor: string | null; hidden_blind_cases: number } =
      await unwrap(
        engine.GET('/api/v1/evaluation/runs/{run_id}/cases', {
          params: {
            path: { run_id: runId },
            query: {
              limit: PAGE,
              ...(slice === null ? {} : { slice }),
              ...(cursor === null ? {} : { cursor }),
            },
          },
          signal,
        }),
      );
    entries.push(...page.items);
    cursor = page.next_cursor;
    hidden = page.hidden_blind_cases;
  } while (cursor !== null && entries.length < MOST);
  return { entries, hidden, isCut: cursor !== null };
}

export interface Tested {
  runId: string;
  /** "v3". */
  name: string;
}

export function PairedCases(props: {
  first: Tested;
  second: Tested;
  /** Null for every category. */
  slice: string | null;
  /** Only these cases. */
  wanted?: (one: PairedCase) => boolean;
}) {
  const { first, second, slice, wanted } = props;
  const found = useRequest(
    async (signal) => {
      const [ours, theirs] = await Promise.all([
        casesOf(first.runId, slice, signal),
        casesOf(second.runId, slice, signal),
      ]);
      return {
        pairs: pairCases(ours.entries, theirs.entries),
        hidden: ours.hidden,
        isCut: ours.isCut || theirs.isCut,
      };
    },
    [first.runId, second.runId, slice],
  );
  return (
    <Load state={found} loadingLabel="Reading the cases of both tests">
      {({ pairs, hidden, isCut }) => (
        <Pairs {...props} wanted={wanted} pairs={pairs} hidden={hidden} isCut={isCut} />
      )}
    </Load>
  );
}

function Pairs(props: {
  first: Tested;
  second: Tested;
  slice: string | null;
  wanted?: ((one: PairedCase) => boolean) | undefined;
  pairs: readonly PairedCase[];
  hidden: number;
  isCut: boolean;
}) {
  const { first, second, slice, wanted, pairs, hidden, isCut } = props;
  const shown = useMemo(() => (wanted ? pairs.filter(wanted) : pairs), [pairs, wanted]);
  const result = (tested: Tested, side: 'first' | 'second'): Column<PairedCase> => ({
    id: side,
    header: tested.name,
    minWidth: 7,
    grow: 0,
    cell: (row) => (
      <Link to={`/evaluation/runs/${tested.runId}/cases/${row.id}`}>
        <StatusLabel tone={row[side] ? 'good' : 'bad'}>{row[side] ? 'Right' : 'Wrong'}</StatusLabel>
      </Link>
    ),
  });
  return (
    <div className="nx-stack">
      {shown.length === 0 ? (
        <EmptyState title="There is no such case to show" />
      ) : (
        <>
          <p>
            {plural(shown.length, 'case', 'cases')}
            {isCut && `, from the first ${formatNumber(MOST)} of the test set`}. A result opens the
            answer.
          </p>
          <DataTable
            label="Cases of both tests"
            columns={[
              {
                id: 'question',
                header: 'Question',
                minWidth: 14,
                grow: 4,
                cell: (row) => <span dir="auto">{row.question}</span>,
              },
              ...(slice === null
                ? [
                    {
                      id: 'slice',
                      header: 'Category',
                      minWidth: 8,
                      cell: (row: PairedCase) => <span dir="auto">{row.slice}</span>,
                    },
                  ]
                : []),
              result(first, 'first'),
              result(second, 'second'),
            ]}
            rows={shown}
            rowId={(row) => row.id}
          />
        </>
      )}
      {hidden > 0 && (
        <p className="nx-hint">
          {plural(hidden, 'case', 'cases')} of the blind part count too. Nobody sees them, so that
          no model can be made to fit them.
        </p>
      )}
    </div>
  );
}
