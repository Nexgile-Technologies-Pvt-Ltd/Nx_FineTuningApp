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
| Something that is not real data | `SampleDataNotice` |
| Numbers, money, times | `formatNumber`, `formatMoney`, `formatDateTime` and the others. Never your own |

## Rules

- Colours, spaces and sizes come from [`src/styles/tokens.css`](src/styles/tokens.css). Never write a raw colour. Dark mode and high contrast then work by themselves.
- Never show a state by colour alone.
- Use logical CSS (`margin-inline-start`, not `margin-left`), so that right-to-left text works.
- For words on the screen, follow [`TEXT.md`](TEXT.md).
- Do not pass an inline `style` attribute through HTML text. The app's content security policy blocks it. React's `style` prop is fine.

Something missing? Comment on [epic #4](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/4) with the exact part you need.
