# How Depl0y measures development status

Depl0y reports three independent figures. They answer different questions and are never added together or
folded into a single "completion" number.

| Indicator | Question it answers |
|---|---|
| **Development completion** | How much of the current release has been built? |
| **Testing & validation** | How much of it has been shown to work, and how strongly? |
| **Production readiness** | How much of it can someone rely on in production today? |

All three come from one feature inventory, [`docs/roadmap.json`](roadmap.json).
[`scripts/dev_status.py`](../scripts/dev_status.py) validates it and generates [ROADMAP.md](../ROADMAP.md),
the README status block, the badges in [`docs/badges/`](badges/), the light and dark progress images and the
machine-readable [`docs/dev-status.json`](dev-status.json).

## The feature inventory

Each feature in `docs/roadmap.json` has:

| Field | Values | Meaning |
|---|---|---|
| `scope` | `current`, `future` | `future`: later releases, optional enhancements, aspirational work. Excluded from all three figures. |
| `implementation` | `complete`, `substantial`, `partial`, `early`, `not_started` | How much of it exists in the code. |
| `validation` | list of `production`, `automated`, `demo` (empty = untested) | Every kind of test evidence it has. |
| `readiness` | `ready`, `limited`, `not_ready` | Whether to rely on it in production. |
| `verified` | date | When production validation was last observed. Required with `production`, forbidden without it. |
| `blockedBy` | text | What stops it being tested or released (for example, no hardware to test on). |
| `note` | text | The evidence, in words: what was seen, where, or why there is none. |

A feature is listed once. Sub-features that cannot be shipped or tested separately belong in its note, not
in their own row.

## Development completion

| Implementation | Credit | When to use it |
|---|---|---|
| `complete` | 100% | Fully implemented — **whether or not it has been tested**, and even with minor bugs or cosmetic issues. |
| `substantial` | 75% | Works, but a named, non-core part is missing. |
| `partial` | 50% | Significant functionality missing, or a major functional defect. |
| `early` | 25% | A skeleton: settings that nothing reads, a placeholder view, a stub or a mock. |
| `not_started` | 0% | No code. |

A feature is **not** marked incomplete because it lacks tests, QA, a security review, a documentation review or
formal acceptance; those show up in the other two figures. Conversely, placeholders, mock implementations,
empty interfaces and non-functional stubs never count as complete.

## Testing & validation

The feature's strongest evidence decides its credit:

| Validation | Credit | Evidence |
|---|---|---|
| `production` | 100% | Seen working on real infrastructure: the production install, a real Proxmox cluster or BMC. The note names what was seen; `verified` dates it. |
| `automated` | 50% | Exercised by automated tests that run in CI, but not yet seen on real infrastructure. |
| `demo` | 25% | Exercised by hand only against the mock demo instance (mock Proxmox and Redfish servers). |
| *(none)* | 0% | No test evidence. |

Automated tests earn half credit because Depl0y's job is to drive real Proxmox clusters and real BMCs, which
the tests simulate. Nothing earns testing credit without named evidence, and automation never records test
results in the inventory.

## Production readiness

| Readiness | Credit | Rule |
|---|---|---|
| `ready` | 100% | `complete`, validated in `production`, not blocked, no open major defect. Enforced by the generator. |
| `limited` | 50% | `complete` or `substantial`, at least partly validated in `production`, with a named limitation: parts not yet verified, a known defect, or a gap. Features tested only by automated tests or on the mock demo are `not_ready` until something has been seen on real infrastructure. |
| `not_ready` | 0% | Anything else. |

## Calculation

For each indicator: the sum of every current-release feature's credit, divided by 100 × the number of
current-release features, **rounded down**. Categories are calculated the same way over their own features.
Future features are excluded, so adding ideas to the roadmap never lowers the current figures; moving a
feature from `future` to `current` is a deliberate scope decision and is visible in the diff.

## Keeping it accurate

- Change a feature's fields **in the same commit** as the work that changes them, then run
  `python3 scripts/dev_status.py` and commit the regenerated files with it.
- A commit that changes product code (`backend/app/`, `frontend/src/`, `install.sh`, `uninstall.sh`,
  `scripts/depl0y-update`, `nginx/`) without touching `docs/roadmap.json` needs a trailer:
  `Roadmap: <item-id>` for work on a feature whose fields do not change, or `Roadmap: none` for work that is not
  on the roadmap (refactors, small fixes). If a tooling or documentation commit includes a trailer, it must
  follow the same format because a squash merge may combine it with product changes. Put explanations
  on a separate line.
- [`.github/workflows/dev-status.yml`](../.github/workflows/dev-status.yml) runs on every push and pull request:
  it tests the generator, checks each pushed commit for reconciliation, and recalculates. On a branch, stale
  generated files fail the check; on `main` they are regenerated and committed by the workflow through the
  normal branch ruleset.
- Grade from the code and from evidence, never from intent: read the endpoint, the service and the view
  before calling something complete, and record where production evidence came from.

## History

Before 2.2.117 the roadmap used a single figure that counted only features verified on a production install
(44% on 2026-11-30). That mixed implementation with verification: built but untested features counted as
unfinished. The three figures above replace it.
