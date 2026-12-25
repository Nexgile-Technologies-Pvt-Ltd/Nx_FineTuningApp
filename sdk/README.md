# nx-finetuning

The Python package and the command line tool `nxft` for Nx FineTuningApp. They need Python 3.10 or newer and no other package.

The guides are in the app, under “API”, and in the repository: [Python package](../docs/api/sdk.md), [command line](../docs/api/command-line.md), [webhooks](../docs/api/webhooks.md).

## For developers of the app

- `nx_finetuning/types.py` is made from the description of the routes: `uv run python sdk/tools/make_types.py`.
- `sdk/tests/test_fits_the_app.py` fails when a route or a field that customers' scripts use goes away.
- `uv build sdk --wheel` makes the file that the page “API” of the app gives out too.
- The reasons for all of this are in [E21.2](../docs/decisions/E21.2.md).
