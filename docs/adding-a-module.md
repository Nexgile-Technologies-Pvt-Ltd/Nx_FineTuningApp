# Build your module

Every module already exists as an empty package. Copy the pattern of `hello`, the example module.

| What | Where | In `hello` |
| --- | --- | --- |
| Settings: title, owner, on or off | `engine/nx_engine/modules/<module>/module.toml` | [module.toml](../engine/nx_engine/modules/hello/module.toml) |
| What others can call | `engine/nx_engine/contracts/<module>.py` | [hello.py](../engine/nx_engine/contracts/hello.py) |
| A stand-in for others to build against | `engine/nx_engine/fakes/<module>.py`, class `Fake<Contract>` | [hello.py](../engine/nx_engine/fakes/hello.py) |
| The real thing | `service.py`, with a function `create()` that returns it | [service.py](../engine/nx_engine/modules/hello/service.py) |
| Tables | `models.py`, each name starts with `<module>_` | [models.py](../engine/nx_engine/modules/hello/models.py) |
| Changes to tables | `uv run nx migration <module> "what changes"` writes one | [migrations](../engine/nx_engine/modules/hello/migrations/) |
| Routes, below `/api/v1/<module>` | `api.py`, `router` | [api.py](../engine/nx_engine/modules/hello/api.py) |
| Screens and menu entries | `apps/desktop/src/renderer/features/<module>/feature.tsx`, see [feature.ts](../apps/desktop/src/renderer/app/feature.ts) | [feature.tsx](../apps/desktop/src/renderer/features/hello/feature.tsx) |
| Tests | `tests/` in the module, `*.test.tsx` beside the screen | [test_hello.py](../engine/nx_engine/modules/hello/tests/test_hello.py) |

## Use another module

```python
from nx_engine.contracts.projects import Projects
from nx_engine.core import registry

registry.get(Projects).get_line(line_id)
```

You get the real module when it is enabled, and its stand-in otherwise. Stand-ins answer only in development and in tests. In a release, a missing module gives the error `core.module_not_available`. While a stand-in is in use, the app shows a "sample data" notice.

Ask for a contract when you need it, inside a function, and not while your file is being imported. If your service takes its parts in the constructor, `create()` is the place to fill them in:

```python
def create() -> Registry:
    return RegistryService(session=db.session, projects=registry.get(Projects))
```

## Use the database

```python
from nx_engine.core import db

with db.session() as session:  # read and write, saved at the end of the block
    ...
with db.read_session() as session:  # read only
    ...
```

One writer runs at a time, so keep `session()` blocks short: no model calls and no downloads inside.

## Hide unfinished work

`enabled = false` in `module.toml` means no route, no table and no menu entry. To work on a hidden module:

```
uv run nx dev --enable <module>
```

Its own tests always run with the module switched on.

## Errors

Raise an exception with `code` (`<module>.<name>`), `detail` and `next_step`. The API turns it into `application/problem+json`. The HTTP status comes from a `status` attribute on the class. Without one it is guessed from the name: `not_found` gives 404, `conflict`, `in_use` or `busy` 409, `refused` or `not_allowed` 403, `unavailable` or `locked` 503, and anything else 400. The classes in [errors.py](../engine/nx_engine/core/errors.py) set it for you.

## Fixtures for tests

| Fixture | Gives you |
| --- | --- |
| `client` | A signed-in HTTP client on an engine with an empty workspace |
| `workspace` | The same workspace without HTTP. `db.session()` and `registry.get()` work |
| `fakes` | A registry in which every module is a stand-in. No workspace, so it is fast |

## A new library

Add it to `engine/pyproject.toml`, or with `pnpm --filter @nexgile/desktop add <package>` for a screen. Then run `uv run nx setup` and push the lockfile together with your code. `uv run nx check` looks at the licence of every package, also the ones that yours brings along, and refuses those that [AGENTS.md](../AGENTS.md) does not allow.
