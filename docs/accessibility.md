# Accessibility report

NFR-15 asks for [WCAG 2.2](https://www.w3.org/TR/WCAG22/) level AA on every screen. **We do not claim that yet.** Nobody has used the app with a screen reader, and three findings are open. This page says what was tested, how, and what does not meet the standard. Owner: dev168 ([#58](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/58)).

State of December 25, 2026, 18:50 UTC. Everything here was tested on Linux in Chromium 159, with the screens as the desktop app has them. Not in the desktop window, and not on Windows or macOS.

## What does not meet the standard

| Where | Criterion | What is wrong | Where it is tracked |
| --- | --- | --- | --- |
| Compute, "Methods and model sizes" | 2.5.3 Label in name (A) | The buttons show "Slowly" or "No", but have another name for a screen reader and for voice control | [#15](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/15), dev223 |
| Sources, the list | 2.5.3 Label in name (A) | The button shows "Sync now", but its name is "Sync “Sample folder” now". Who says "click Sync now" does not reach it | [#8](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/8), dev170 |
| Keys of agents | 2.2.1 Timing adjustable (A), as [#58](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/58) reads it | Nobody is warned before a key ends | [#19](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/19), dev149 |

The list `KNOWN` in [accessibility.browser.ts](../apps/desktop/e2e/accessibility.browser.ts) holds the first two. Every other finding fails the test.

## What was not tested

- **No screen reader.** The main path has to be done once with NVDA on Windows and once with VoiceOver on macOS. That needs a person at such a computer.
- **No test by people with a disability.**
- **Some forms for team servers.** The list of servers, the warning before a session ends and six steps of signing in were tested with a played server ([team-server.browser.ts](../apps/desktop/e2e/team-server.browser.ts)). The forms for a new server, for the first setup and for the emergency code were not opened.
- **Windows high contrast mode.** Chromium's setting for it was tested on the shared components only, not on the screens.
- **Screens that were only seen empty.** A run of a teacher, a search for good settings, a model in the catalogue, a live check with a result, a sample for personal data, a judge and its labels: the test workspace has none, so only their message "not found" was checked.
- Exported files, such as reports and pictures of charts.

## How each criterion was tested

"Program" means that [axe-core](https://github.com/dequelabs/axe-core) 4.14 looked for it on each screen, in the light and the dark theme. A program finds only a part of what can be wrong.

| Criterion | How |
| --- | --- |
| 1.1.1, 1.3.1, 1.3.4, 1.3.5, 1.4.3, 1.4.12, 2.2.2, 2.4.1, 2.4.2, 2.4.4, 2.5.3, 2.5.8, 3.1.1, 3.1.2, 3.3.2, 4.1.2 | Program, on every screen |
| 1.4.1 Use of colour | Own tests of the shared components and charts: no state is shown by colour alone |
| 1.4.4 Resize text | Own tests of the shared components and the frame at 200% |
| 1.4.10 Reflow | Own test on every screen, 320 pixels wide |
| 2.1.1 Keyboard, 2.4.3 Focus order | One walk through the main path with the keyboard alone, see below. On the other screens only the Tab key was followed |
| 2.1.2 No keyboard trap | Own tests of the shared dialog and menu |
| 2.1.4 Single-key shortcuts | Read in the code: only the review of rows has them, and only while it has the focus |
| 2.2.1 Timing adjustable | Read in the code: only sessions of the team server and keys of agents end by themselves. See the table above |
| 2.4.7 Focus visible, 2.4.11 Focus not hidden | Own test on every screen, at each of the first 150 stops of the Tab key |
| 2.5.7 Dragging | Read in the code: only files can be dragged, and a button does the same |
| 3.3.1 Errors, 3.3.3 Suggestions | Own tests of the shared form: the focus goes to the first wrong field, and the message says what to do |
| 3.3.4 Prevention of errors | Own tests: the shared dialog asks before something is lost |
| 4.1.3 Status messages | Own tests of the shared parts and the job list |
| 1.2.1 to 1.2.5, 1.4.2 | Not applicable. The app has no sound and no video |
| All others | **Not checked** one by one: 1.3.2, 1.3.3, 1.4.5, 1.4.11, 1.4.13, 2.3.1, 2.4.5, 2.4.6, 2.5.1, 2.5.2, 2.5.4, 3.2.1 to 3.2.4, 3.2.6, 3.3.7, 3.3.8 |

## The main path with the keyboard

[keyboard-path.browser.ts](../apps/desktop/e2e/keyboard-path.browser.ts) goes from a file with questions and answers to a trained model that was tested. It uses only Tab, the arrows, Space, Enter and typing: project, model line, import, split, freeze, fit check, decision, training, test set, test run. The engine is the real one. The models and the training program are made up, because they need a graphics card. The file dialog belongs to the operating system, and the test answers it.

Not on this path: documents as a source, their curation, questions and answers that a teacher writes, release and serving.

Found on this path and repaired: when a screen had loaded, or a button made room for a form, the focus was lost. A screen reader then starts at the top of the window again. The frame now keeps the focus near its place (`app/keep-focus.ts`).

## Four cases that a program does not see

| Case | What happens | Test |
| --- | --- | --- |
| A chart has a million points | A screen reader gets the headline, one stop for the drawing, and a table that holds only the visible rows | `packages/ui/tests/charts.spec.ts`, "one million points stay usable" |
| Live values change every second | Nothing is read out. When a job stops, one sentence says so, with the reason | `app/frame.test.tsx`, "are read out when they end" |
| A dialog opens | The focus goes into it, and back to the button afterwards | `packages/ui/tests/gallery.spec.ts` |
| A session or a key ends | A warning comes in time, and is read out once | `packages/ui/src/components/ends-soon.test.tsx`. In use for the session on a team server (`features/desktop/servers/servers.test.tsx`) and for the keys of the local API. Keys of agents do not have it yet |

## Run it again

```
uv run nx e2e --enable curation --enable datasets --enable distill --enable evaluation --enable router --enable serving --enable traces --enable training -- accessibility.browser keyboard-path.browser team-server.browser
```

Without `--enable`, the modules that are switched off by default are skipped, and the test says so.

## The test with a screen reader

For a person with [NVDA](https://www.nvaccess.org/download/) on Windows and a person with VoiceOver on macOS. Write the versions of both the screen reader and the system into this page.

1. Start with an empty workspace. Do not use the mouse, and switch the screen off if you can.
2. Follow the steps of the main path above.
3. For each step, write down what was read out, and whether you knew what to do next.
4. Open the chart of the training run. Is the finding read out? Can you read the table?
5. Leave the training running and go to another screen. You should hear once that it has ended, and nothing before.
