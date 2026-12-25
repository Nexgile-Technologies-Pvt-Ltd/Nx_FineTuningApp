# Roles and rights on the team server

This page is made from the table in the code. Do not edit it by hand:
`uv run python -m nx_engine.modules.security.identity.roles_page`.

The desktop app has one user, who may do everything. On the team server, each person has one or more
of four roles, for one project or for every project. The roles come from their groups at the login
service. [Set up the login](sign-in.md) says how.

| What | Admin | Builder | Approver | Viewer | Name in the code |
| --- | --- | --- | --- | --- | --- |
| See dashboards, lists, logs and evidence packs | yes | yes | yes | yes | `look` |
| Read documents, training data, test cases and answers | no | yes | yes | no | `read_content` |
| Review and label | no | yes | yes | yes | `review` |
| Connect sources, prepare data, train and compare | no | yes | no | no | `build` |
| Write the tests and the rules for a release | no | no | yes | no | `set_rules` |
| Open the blind test set | no | no | yes | no | `read_blind_test` |
| Approve datasets, models and routing | no | no | yes | no | `approve` |
| Manage budgets, prices, allowed models and settings | yes | no | no | no | `manage` |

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

A route without this text is refused on the server, and fails the check on `main`. Routes from before
this rule are in `engine/nx_engine/modules/security/identity/rights.toml`. A text in your own file counts
more than that table.

Admins do not read training content. So when an Admin may call a route whose answer has a field such as
`text`, `messages` or `question`, the route says what it is:
`"x-no-training-content": "the text of a licence"`.
