/** The list of prices, and the way to add, import, check and change them. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  CheckboxField,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  PageHeader,
  SearchField,
  SidePanel,
  StatusLabel,
  Toolbar,
  useCursorRows,
  formatDate,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { ImportPrices } from './ImportPrices';
import { PriceDetails } from './PriceDetails';
import { PriceForm } from './PriceForm';
import { pathLabel, type Price, type PriceEntry, priceLabel } from './text';

const columns: Array<Column<PriceEntry>> = [
  { id: 'item', header: 'Model or GPU', cell: (row) => row.price.item, minWidth: 14, grow: 2 },
  {
    id: 'path',
    header: 'Way of buying',
    cell: (row) => pathLabel(row.price),
    minWidth: 14,
    grow: 2,
  },
  {
    id: 'price',
    header: 'Price for 1M tokens or 1 hour',
    cell: (row) => priceLabel(row.price),
    minWidth: 16,
    grow: 2,
  },
  {
    id: 'starts',
    header: 'Counts from',
    cell: (row) => formatDate(row.price.starts_on),
    minWidth: 8,
  },
  { id: 'state', header: 'State', cell: (row) => <PriceState entry={row} />, minWidth: 14 },
];

function PriceState({ entry }: { entry: PriceEntry }) {
  if (entry.withdrawn_at) return <StatusLabel tone="quiet">Not in use</StatusLabel>;
  if (entry.needs_check) return <StatusLabel tone="warn">Check this price</StatusLabel>;
  return <StatusLabel tone="good">{`Read ${formatDate(entry.price.read_on)}`}</StatusLabel>;
}

type Open =
  | { what: 'details'; entry: PriceEntry }
  | { what: 'form'; from: Price | null }
  | { what: 'import' }
  | null;

/** `/pricing?price=<id>` opens one price, also when it is not in use any more. */
export function PricesScreen({ query: address }: ScreenProps) {
  const [text, setText] = useState('');
  const [withdrawn, setWithdrawn] = useState(false);
  const [open, setOpen] = useState<Open>(null);
  const [version, setVersion] = useState(0);
  const linked = address.get('price');
  useEffect(() => {
    if (!linked) return;
    const controller = new AbortController();
    unwrap(
      engine.GET('/api/v1/pricing/prices/{price_id}', {
        params: { path: { price_id: linked } },
        signal: controller.signal,
      }),
    ).then(
      (entry) => controller.signal.aborted || setOpen({ what: 'details', entry }),
      () => controller.signal.aborted || setText(linked), // the list then says that nothing matches
    );
    return () => controller.abort();
  }, [linked]);
  const rows = useCursorRows<PriceEntry>(
    async ({ cursor, limit, signal }) => {
      const query = { cursor, limit, text, withdrawn };
      const page = await unwrap(
        engine.GET('/api/v1/pricing/prices', { params: { query }, signal }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [text, withdrawn, version],
  );
  const close = () => setOpen(null);
  const done = () => {
    close();
    setVersion((old) => old + 1);
  };
  const add = (
    <Button variant="primary" icon="add" onClick={() => setOpen({ what: 'form', from: null })}>
      Add price
    </Button>
  );

  return (
    <div className="nx-stack">
      <PageHeader
        title="Prices"
        actions={
          <>
            <Button icon="upload" onClick={() => setOpen({ what: 'import' })}>
              Import prices
            </Button>
            {add}
          </>
        }
      >
        What models and GPUs cost. The fit check, the cost records and the router use these prices.
      </PageHeader>
      <Toolbar label="Filters">
        <SearchField
          label="Search prices"
          placeholder="Search a model, GPU or provider"
          value={text}
          onChange={setText}
        />
        <CheckboxField
          label="Show prices that are not in use"
          checked={withdrawn}
          onChange={setWithdrawn}
        />
      </Toolbar>
      <DataTable
        label="Prices"
        columns={columns}
        rows={rows}
        rowId={(row) => row.price.id}
        onOpenRow={(entry) => setOpen({ what: 'details', entry })}
        whenEmpty={
          text ? (
            <EmptyState
              title="No price matches"
              action={<Button onClick={() => setText('')}>Clear the search</Button>}
            >
              A model without a price has an unknown cost, never a cost of zero.
            </EmptyState>
          ) : (
            <EmptyState title="No prices yet" action={add}>
              Without prices the app cannot say what a model costs.
            </EmptyState>
          )
        }
      />
      <SidePanel
        open={open?.what === 'details'}
        title={open?.what === 'details' ? open.entry.price.item : ''}
        onClose={close}
      >
        {open?.what === 'details' && (
          <PriceDetails
            entry={open.entry}
            onChanged={done}
            onEdit={() => setOpen({ what: 'form', from: open.entry.price })}
          />
        )}
      </SidePanel>
      <Dialog
        open={open?.what === 'form'}
        title={
          open?.what === 'form' && open.from ? `New price for ${open.from.item}` : 'Add a price'
        }
        onClose={close}
      >
        {open?.what === 'form' && <PriceForm from={open.from} onSaved={done} onCancel={close} />}
      </Dialog>
      <Dialog open={open?.what === 'import'} title="Import prices" size="large" onClose={close}>
        <ImportPrices onSaved={done} onCancel={close} />
      </Dialog>
    </div>
  );
}
