# Contributing

- Run `./check.sh` before every commit; it runs the database, route and design suites and the build check against a local PostgreSQL.
- Keep the layout flat. Every source file opens with three plain-English lines: what it is for, what uses it, what would break without it.
- Raw colours, sizes and durations live only in `app/static/tokens.css`.
- Never commit secrets, tenant or subscription IDs, real names or real organisations. Configuration comes from environment settings.
