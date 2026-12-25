# How we write on the screen

One style for buttons, errors and refusals, so that 14 people sound like one. The app frame and the components already follow it.

## Everywhere

- Short sentences. Plain words. Speak to the user as "you". The app is "the app", not "we".
- Sentence case: "Create project", not "Create Project".
- No code without an explanation, and no exclamation marks.
- The same thing always has the same name: project, model line, dataset version, test set, candidate, run, gate. Take the names from [Core objects](../../docs/requirements.md#core-objects).
- Put names that a user typed in “quotes”.
- Give the number, not a judgement: "150 of 5,000 rows", not "some rows".
- When a value is not known, write "no data" or "not available". Never write 0.

## Buttons

A verb, and the thing it acts on.

| Write | Not |
| --- | --- |
| Create project | OK, Submit |
| Delete for good | Yes |
| Keep editing / Discard changes | Yes / No |
| Try again | Retry operation |

A button that cannot be used stays visible, and `blockedReason` says why and what to do: "The test set has 40 cases. The gate needs 200. Add cases first."

## Errors

Two sentences: what happened, and what to do now. The engine sends them as `detail` and `next_step`, and `ErrorState` shows both.

| Write | Not |
| --- | --- |
| The disk is full, so the project was not saved. Free some space, then press the button again. Your text is still here. | Error 28: ENOSPC |
| The folder “Claims 2026” cannot be found. Check that the drive is connected, or choose another folder. | Invalid path |

- Never blame the user, and never say "invalid" without saying what would be right.
- Say what was kept and what was lost.
- An error on a field says how to put it right: "Enter a number above 0."

## Refusals

A refusal is a decision, not an error. It always has three parts, and `Refusal` asks for each of them:

1. **The rule**, in words: "Every slice must reach 90% at the lower end of its interval."
2. **The number or fact** behind it: "Spanish claims could be as low as 84.9%, from 60 cases."
3. **The next step**: "Add Spanish examples to the dataset, then train again."

## Empty screens

Say what is not there, why someone would want it, and offer the first step as a button: "No model lines yet. A model line holds everything for one capability, such as claims triage. [Create model line]"

## Chart headlines

State the finding, then say whether anyone has to act: "150 of 5,000 rows will be cut. Raise the limit or shorten them." When the sample is too small for a claim, write "no clear difference".

## Made-up data

Sample data is always labelled on the screen with `SampleDataNotice`, and the names start with "Sample".
