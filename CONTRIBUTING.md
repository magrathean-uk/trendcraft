# Contributing

- Run `./check.sh` before every commit and before every deployment; it runs the database, route and design suites, the build check and the infrastructure dry runs against a local PostgreSQL. It is the only gate: a push to `main` starts nothing.
- Deploy by hand from a clean `main` with `infra/deploy.sh test`, then `infra/deploy.sh prod` once test is healthy on the same commit. Where no test site is kept, use `infra/deploy.sh --checked-commit <full SHA> prod` after the full `./check.sh` passes on that exact commit (see `infra/README.md`).
- Keep the layout flat. Every source file opens with three plain-English lines: what it is for, what uses it, what would break without it.
- Raw colours, sizes and durations live only in `app/static/tokens.css`.
- Never commit secrets, tenant or subscription IDs, real names or real organisations. Configuration comes from environment settings.
