"""Writes docs/roles.md from the table of rights:

uv run python -m nx_engine.modules.security.identity.roles_page
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from nx_engine.contracts.security import Right
from nx_engine.modules.security.identity.rights import RIGHTS_OF, ROLE_TITLES, TITLES
from nx_engine.modules.security.identity.roles import Role

FILE: Final = Path(__file__).parents[5] / "docs" / "roles.md"

_BEFORE = """\
# Roles and rights on the team server

This page is made from the table in the code. Do not edit it by hand:
`uv run python -m nx_engine.modules.security.identity.roles_page`.

The desktop app has one user, who may do everything. On the team server, each person has one or more
of four roles, or a custom role, for one project or for every project. The roles come from their groups at the login
service. [Set up the login](sign-in.md) says how.

"""

_AFTER = """
## What the table does not show

- **Several roles add up.** But nobody approves their own work, whatever their roles are.
- **Each project is separate.** A person sees only the projects in which they have a role. Something
  from another project is "not found", also when they know its ID.
- **What all projects share** needs the role for every project: the settings of the server, prices,
  allowed models, the connections to models, and the rules that send requests to models. Everybody
  sees the catalogue of models, but trained models stay in their project.
- **Admins do not read documents and training data.** An admin who needs to read them gets a second
  role from the login service, and the activity log shows it.
- **The instruction that a model gets** (the system prompt) counts as a setting. People who may
  only look see it next to the results of a test.
- **A role that is taken away** ends at once. A job that already runs goes on.
- **Some things work only in the app on one computer,** such as choosing a folder for the workspace.
- **Refused requests** are in the activity log.

## What may this person do, and why?

Security › People and roles has everybody who has signed in once, and everybody whom a login service has
sent. For each person it shows what they may do, in which projects, and because of which group and role.
When the login service sends no list, the groups are those of the last sign-in, and the page says so.

## Custom roles

The four roles are enough for most companies. If you have to split duties further, an Admin can make a role
from the rights in the table above, and limit it to business units, classes of data and regions.

- **Nobody makes a role that may do more than they may do themselves.** Whoever makes it needs each of its
  rights for every project. An Admin alone can make a role that manages. For a role that builds, the
  same person has to be a Builder for every project as well.
- **Limits.** The business unit is in the project. An Admin sets the class of data and the region of each
  project on the same page, in the words of your company. All limits have to fit. A project without a
  class or a region fits no such limit, so the role does not cover it.
- **A change counts from the next request on,** for everybody who has the role.
- **A role that a group still has cannot be removed.** The app names the groups.
- **Nobody approves their own work,** with a custom role neither.

## The database

The team server needs PostgreSQL (tested with version 16). The database itself keeps the projects apart: at the
start, the server gives each table
[rules for rows](https://www.postgresql.org/docs/current/ddl-rowsecurity.html), and each request then
gets only the rows of its projects, whatever it asks for.

These rules do not count for a powerful user of the database, so the server refuses to start with one.
Give it a user of its own, who owns its database and nothing else:

```sql
CREATE ROLE nx_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '...';
CREATE DATABASE nx OWNER nx_app;
```

Whoever runs the database can still read all of it. Give that access to few people.

## For developers

The engine checks each request before your code runs. A route says what it needs in its own file:

```python
@router.post("/runs", openapi_extra={"x-right": "build", "x-audit": ["training.run_started"]})
```

| Text | Who gets in |
| --- | --- |
| `"build"`, or another right of the table | Whoever has this right in some project. The database then shows only those projects |
| `"build everywhere"` | Whoever has this right for every project. For things that all projects share |
| `"everyone"` | Everybody who is signed in. For things that are no secret, such as licences |
| `"desktop_only"` | Nobody on the team server |
| `"login_service"` | Only a login service, with its own token. For the list of people and groups that it sends |

A route without this text is refused on the server, and fails the check on `main`. Routes from before
this rule are in `engine/nx_engine/modules/security/identity/rights.toml`. A text in your own file counts
more than that table.

Admins do not read training content. So when an Admin may call a route whose answer has a field such as
`text`, `messages` or `question`, the route says what it is:
`"x-no-training-content": "the text of a licence"`.

**A new table** belongs to a project when it has a column `project_id` or `line_id`, or a foreign key to a
table that belongs to one. Then there is nothing to do. Otherwise say it in the model, or the check on `main` fails:

```python
__table_args__ = {"info": {"projects": "line_id in projects_lines.id"}}
__table_args__ = {"info": {"projects": "shared: everybody may see prices"}}
```

**A new event** goes to the people of its project when its data has a `project_id`, or a `line_id`. Any
other event reaches only people with a role for every project.

**On PostgreSQL** `db.current().path` does not exist. The folder is `host.workspace().folder`.
"""


def page() -> str:
    names = [ROLE_TITLES[role] for role in Role]
    rows = [
        f"| {' | '.join(['What', *names, 'Name in the code'])} |",
        f"| --- |{' --- |' * (len(names) + 1)}",
        *(
            f"| {TITLES[right]} | {' | '.join(_yes(right, role) for role in Role)} | `{right.value}` |"
            for right in Right
        ),
    ]
    return _BEFORE + "\n".join(rows) + "\n" + _AFTER


def _yes(right: Right, role: Role) -> str:
    return "yes" if right in RIGHTS_OF[role] else "no"


if __name__ == "__main__":
    FILE.write_text(page(), encoding="utf-8")
