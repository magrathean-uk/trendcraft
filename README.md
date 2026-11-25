# Client portal slice

A thin customer portal on fictional data. Several client organisations sign in to the same portal and each sees only its own orders, products, people, reports and point of contact. Isolation is enforced in the database by row-level security, tested so the tests cannot pass vacuously, and visible on a staff audit page.

Work in progress.

## Run it locally

Needs Python 3.13 (3.12 or later works) and PostgreSQL 16 or later running locally, for example on macOS:

```bash
brew install python@3.13 postgresql@18 && brew services start postgresql@18
```

Then one command runs the build check and every test suite against a throwaway local database, with no cloud resource:

```bash
./check.sh
```

The first run creates a private Python environment in `.venv` (ignored by git) and installs `requirements-dev.txt` into it; later runs reuse it. Set `PYTHON` to use another environment, or `ADMIN_DATABASE_URL` to point at a PostgreSQL superuser login other than the local socket.
