# Contributing

## Checks

Run `./check.sh` before every commit and every release. It builds a throwaway local PostgreSQL database and runs, in order: the JavaScript type check, the build check, the design lint, the document pointer check, the infrastructure dry runs and every test suite, then the browser suite (`--quick` skips the browser suite, which takes several minutes). It is the only gate: a push to `main` starts nothing. Releases are in [`infra/README.md`](infra/README.md).

Point `ADMIN_DATABASE_URL` at a server you own: the checks reset the `portal_app` and `portal_owner` passwords on it.

## House rules

- Keep the layout flat: `app/`, `migrations/`, `demo_data/`, `checks/`, `tests/`, `infra/`, `tools/`, `docs/`.
- Every source file opens with three plain-English lines: what it is for, what uses it, what would break without it.
- A schema change is a new numbered file in `migrations/`; an applied migration is never edited.
- Raw colours, sizes and durations live only in `app/static/css/tokens.css` (`checks/design_lint.py` enforces it); the rest of the design system is in [`DESIGN.md`](DESIGN.md).
- Moving code that `docs/explain-it.md` cites means updating its line ranges; `checks/explain_it_pointers.py` fails until they land on what they name.
- Never commit secrets, tenant or subscription IDs, real names or real organisations. Configuration comes from environment settings.
- Write in UK English and sentence case.
