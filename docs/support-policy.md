# How long a release is supported

For the team server (NFR-16). **Every number here is proposed.** It is a promise to customers, so Aryan has to confirm it before the first release.

| | Usual release | Long-term release |
| --- | --- | --- |
| How often | about every month | once a year |
| Corrections | until the next usual release | 12 months |
| Security corrections | until the next usual release | 24 months |
| Name | `1.4.0` | the first release of a year, marked “long-term” in its notes |

## What an update may change

- **Third number** (`1.4.1` to `1.4.2`): only corrections.
- **Second number** (`1.4` to `1.5`): new functions. The API under `/api/v1`, the settings of the chart and the addresses of agents keep working.
- **First number** (`1` to `2`): may take something away that was marked as old in a release before. The notes name each of them.

## Updating

- From any release to any later one with the same first number, in one step. From one long-term release to the next one, in one step.
- Agents get answers during the update. The API and the screens are away for about a minute, and jobs go on afterwards.
- **Going back one release works without a backup,** with `helm rollback`. The database keeps what the newer release has added. When a release cannot keep this, its notes say so first.
- Make a backup before each update all the same. It is the way back over more than one release.

## What the server runs on

- Kubernetes: the versions that [the Kubernetes project supports](https://kubernetes.io/releases/) when the release comes out.
- PostgreSQL: 16 and newer, as long as [the PostgreSQL project supports it](https://www.postgresql.org/support/versioning/).

## For developers

- What a release uses goes away one release later at the earliest, see [E02.5](decisions/E02.5.md#going-back-one-version).
- With each release: `uv run nx mark-release <version>`, and push `engine/releases.json` with it.
