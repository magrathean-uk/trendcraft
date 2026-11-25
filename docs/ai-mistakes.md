# Mistakes the agents made

Every real defect an agent introduced while building this, and how it was caught. Newest last.

| Date | What went wrong | How it was caught | Fix |
|---|---|---|---|
| 25/11/26 | The UUID check used `^...$`; Python's `$` also matches before a trailing newline, so `"<uuid>\n"` passed as a tenant ID. | The agent's own parametrised test of non-UUID values. | `re.fullmatch`. |
| 25/11/26 | The Graph permission ID for `email` was written from memory and was wrong. | A read-only query of Microsoft Graph before any script used it. | IDs read from Graph; the script re-checks them on every run. |
| 25/11/26 | A test meant to sit just under the header size limit built a header over it. | First test run. | Smaller padding. |
| 25/11/26 | The first database suite could not detect `FORCE ROW LEVEL SECURITY` being removed, because the app role owns no tables; only the build check noticed. | Deliberately removing FORCE from one table while proving the tests are not vacuous. | Added a per-table test that the table owner sees nothing without the staff role. |
| 25/11/26 | The test superuser connection pointed at the maintenance database, so every write-isolation test failed with "relation does not exist". | First test run. | A superuser address for the throwaway test database. |
| 25/11/26 | The build check read catalogue rows by position while tests handed it dictionary rows. | First test run. | Catalogue reads through a plain tuple cursor. |
| 25/11/26 | `app/cli.py` used `psycopg.rows` without importing it. | Reading the code before the first reset ran. | Explicit import. |
| 25/11/26 | `check.sh` assumed a Python with the dependencies already on PATH; the lead's own "175 passed" came from a shell with a prepared environment, and a fresh shell failed with `No module named 'psycopg'`. | An independent re-run from a plain shell by a second session. | `check.sh` creates and reuses `.venv`, stops plainly when Python or PostgreSQL is missing; README has the setup lines. |
