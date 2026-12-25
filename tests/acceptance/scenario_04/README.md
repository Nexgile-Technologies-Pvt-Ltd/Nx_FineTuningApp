# Scenario 4: three models at once

`uv run python tests/acceptance/run.py 4` runs it with a made-up graphics card. [E22.4](../../../docs/decisions/E22.4.md) says what is real.

## By hand, with a real graphics card

This part needs a computer with an NVIDIA card (12 GB or more) or a Mac with Apple Silicon (32 GB or more). It has **not been run** yet.

1. Install the training pack under Compute.
2. Open a model line with a frozen dataset of at least 200 rows, and choose “New training”.
3. Choose three models of 1 to 4 billion parameters, and one that is far too large for the card, such as one with 70 billion.
4. Show the plan. The large one says “Cannot start” with its memory and the limit. Each of the others shows memory, time and cost. Take a picture of it.
5. Start the three. Close the window while the second one trains. Open the app again after a few minutes.
6. When all have ended, open the comparison. All three stand side by side.
7. Open Compute and look for “Estimates and measurements”. Copy the lines of the three runs into the issue, with the name of the card:

| Model | Memory, estimated | Memory, measured | Time, estimated | Time, measured | Cost, estimated | Cost, booked |
| --- | --- | --- | --- | --- | --- | --- |
