# Scenario 2: from a file to a tested model, without a network

[E22.2](../../../docs/decisions/E22.2.md) says what is real, and lists every step with “works offline” or the words that the app shows.

- `review.scenario.ts`: a person reviews 100 rows with the keyboard alone (#97).
- `unplugged.scenario.ts`: the whole path on a computer without a network.
- `connection.scenario.ts`: what the app says before a step that needs a connection, and what happens when the network goes away, a part is missing or the clock is wrong.

## Run

Load the two models and the add-on packs once, while there is a network. It takes about 8 GB in the folder, and twice as much while it runs:

```
uv run python tests/acceptance/scenario_02/prepare.py <folder>
```

Then run the scenario. It takes about 25 minutes on a processor with 4 cores. The model server alone uses 9 GB of memory:

```
NX_OFFLINE_FILES=<folder> uv run python tests/acceptance/run.py 2 --enable datasets
```

Without `NX_OFFLINE_FILES`, the path says “not run”, and the rest takes about 5 minutes. On Linux the test takes the network away from the app only.

## On Windows and macOS

It has **not been run** there yet. `connection.scenario.ts` says “not run”, because only Linux can cut the network of one program.

1. Run `prepare.py`, then `uv run nx setup` and the scenario once with the network, so that everything is built. The path says “not run”.
2. Turn off Wi-Fi and pull out the cable. Close a VPN too.
3. Run the scenario again with `NX_OFFLINE_FILES`.
4. Turn the network on, and paste `.nx/acceptance/scenario_02.md` into [#205](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/205).

## With an NVIDIA GPU or Apple Silicon

It has **not been run** yet. The steps are the same. `prepare.py` loads the pack for the computer on which it runs. The result names the graphics card. Look at the page of the training: it says on which one the model learned.
