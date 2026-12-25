# Shared components

The parts that every screen is built from, and the chart kit. Owner: dev168.

## See them

```
pnpm --filter @nexgile/ui gallery
```

This opens the gallery on http://127.0.0.1:5199. It shows every component in every state, with switches for the theme, text that is three times as long, right-to-left text, contrast and motion.

## Use them

```tsx
import { Button, DataTable, Load, PageHeader, useRequest } from '@nexgile/ui';
```

The app frame loads `@nexgile/ui/styles.css` once. Your feature needs no import for it.

To start a list screen, copy [`gallery/examples/ListScreen.tsx`](gallery/examples/ListScreen.tsx). It has filters, paging, selection, a panel with details, a form, and all states. Replace two functions and the columns.

| You need | Use |
| --- | --- |
| Data from the engine | `useRequest`, and `Load` to show loading, errors and nothing found |
| A list that can grow | `DataTable` with `useCursorRows` (the engine's cursor paging) or `useIndexedRows` |
| A short, fixed list | `DataTable` with `layout="fit"` |
| A form | `useForm`, `Form` and the fields. Unsaved changes are asked about for you |
| A task in a window | `Dialog`. For the details of a row, `SidePanel` |
| A question before something is lost | `ConfirmDialog`, with `typeToConfirm` when it cannot be undone |
| A state | `StatusLabel`, `JobStatusLabel`, `Progress` |
| A "no" | `Refusal`. It asks you for the rule, the number and the next step |
| A few actions behind one button | `MenuButton` |
| Something that ends by itself, such as a session or a key | `EndsSoon`. It warns in time, and says it once to a screen reader |
| Something that is not real data | `SampleDataNotice` |
| Numbers, money, times | `formatNumber`, `formatMoney`, `formatDateTime` and the others. Never your own |

## Charts

Every chart uses the kit in `@nexgile/ui/charts`. You describe what the chart says, and the kit draws it. It adds the keyboard, the tooltip, the table, and the exports as PNG, SVG and CSV.

```tsx
import { Chart, defineChart } from '@nexgile/ui/charts';

const lengthChart = defineChart<Lengths>({
  id: 'row-lengths',
  question: 'Will long rows be cut off?',
  headline: (data) => ({
    finding: `${data.tooLong} of ${data.total} rows are too long`,
    action: data.tooLong > 0 ? 'Raise the limit, or shorten these rows.' : null,
    tone: data.tooLong > 0 ? 'warn' : 'good',
  }),
  source: (data) => ({
    name: 'Training pairs',
    datasetVersion: data.versionName,
    timeRange: null,
    sampleSize: data.total,
    unit: ['row', 'rows'],
  }),
  plot: (data) => ({
    kind: 'bar',
    x: { label: 'Tokens per row', kind: 'category' },
    y: { label: 'Rows', kind: 'number' },
    series: [{ id: 'rows', name: 'Rows', marks: data.bins.map((bin) => ({ x: bin.name, y: bin.rows })) }],
  }),
  behind: ({ mark }, data) => <RowsOfLength bin={mark.x} version={data.versionId} />,
});

<Chart chart={lengthChart} data={lengths} />
```

| Kind | Use it for |
| --- | --- |
| `line` | Change over steps or time |
| `bar` | Amounts. `stacked` for parts of one whole, `horizontal` for long names |
| `interval` | A value with its uncertainty, against a gate. Several series stand below each other |
| `scatter` | Two measures of each thing |

- **Headline:** the finding with its number, and what to do. `action: null` prints "Nobody needs to act."
- **Comparing two things:** give the interval of the difference as `difference`. When it contains zero, the kit writes "No clear difference" for you. `shareDifference` and `shareInterval` compute intervals for shares.
- **Rows:** `behind` gets the mark that was opened and returns its rows. The kit adds the dataset version, time range and sample size.
- **Missing values:** pass `null`, never 0. The kit draws a gap. On a `bar` and an `interval` with names on the side, the `label` of the mark says why, such as "not tested".
- **Meaning:** set `tone` and a short `note` on a mark. The kit changes the shape as well as the colour.
- **Large data:** a line of more than 2,000 points is drawn with the lowest and highest point of each part, and the chart says so. Add up very large data in the engine, and say it in `sampleNote`.
- **Made-up data:** set `madeUp: true`. The screen and every export then say so.
- **Evidence pack:** `ChartServicesProvider` with `attach` turns on "Attach to evidence pack".

[`gallery/Charts.tsx`](gallery/Charts.tsx) has a complete example of each kind, and [`gallery/Comparisons.tsx`](gallery/Comparisons.tsx) has the charts for precisions and for a student with its teacher. [`gallery/Layers.tsx`](gallery/Layers.tsx) has the charts of what an adapter changed.

`Timeline` shows several measures of one thing below each other on one time axis, with a mark for each thing that changed meanwhile. All panels keep the same edges and the same stretch of time. Describe it with `defineTimeline`. [`gallery/Timeline.tsx`](gallery/Timeline.tsx) has an example. Set `days` on the axis when each mark is a whole day in UTC, and `apart` on a mark that cannot be compared with the one before it, so that no line joins the two.

## Rules

- Colours, spaces and sizes come from [`src/styles/tokens.css`](src/styles/tokens.css). Never write a raw colour. Dark mode and high contrast then work by themselves.
- Never show a state by colour alone.
- Use logical CSS (`margin-inline-start`, not `margin-left`), so that right-to-left text works.
- For words on the screen, follow [`TEXT.md`](TEXT.md).
- Do not pass an inline `style` attribute through HTML text. The app's content security policy blocks it. React's `style` prop is fine.

Something missing? Comment on [epic #4](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/4) with the exact part you need.
