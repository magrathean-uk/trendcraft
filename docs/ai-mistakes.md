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
| 25/11/26 | The build check passed when a customer table's isolation policy was dropped; the isolation tests passed too, because forced row-level security with no policy shows nothing. | Early independent review, by deliberately dropping one policy. | Every customer table must have exactly the pinned policy for every command. |
| 25/11/26 | The build check ignored policies reaching the app login through another role; such a role let customer A read six of customer B's orders. | Early independent review. | Policies are checked for every role the app login inherits; any extra membership fails. |
| 25/11/26 | The write-isolation test was vacuous for delete-only or update-only open policies, because its statements filtered by customer and so pulled in the read policy; an unfiltered delete removed all of customer B's rows in one table. | Early independent review. | Unfiltered update and delete as customer A, with customer B's rows fingerprinted before and after. |
| 25/11/26 | The build check missed write grants on new tables, views and sequences, two kinds of customer-blind foreign key, and allow-listed table names in other schemas. | Early independent review. | One rule per case, each proved by a mutant. |
| 25/11/26 | The sync change summary, which names other customers' records, was readable from any customer request. | Early independent review. | Column-level grant: the app login reads only the stamp. |
| 25/11/26 | Firewall and database commands were first written in an older `az` syntax. | Reading `--help` of the installed `az` before use. | Current syntax. |
| 25/11/26 | A dry run printed part of a placeholder connection string as a password, and claimed a Key Vault reference had resolved when nothing had been looked up. | Reading the dry-run output as the owner would. | Placeholders masked; the dry run says what it would do, not what happened. |
| 25/11/26 | CI dry-ran the scripts with a prefix shorter than the scripts accept, so that job would have failed on its first run. | Running the exact CI commands locally. | A valid prefix. |
| 25/11/26 | Test canaries with six-digit quantities would have overflowed the 32-bit order total into a 500 on the orders list. | Reading the query before running it. | Totals computed as bigint. |
| 25/11/26 | The sync timer's shutdown closed the connection pool while the start-up sync was still running. | "PoolClosed" in the server log during the local page walk. | Shutdown waits for the timer thread. |
| 25/11/26 | The not-yet-assigned page read "tenant tenant ...". | Reading the saved HTML from the page walk. | Template wording. |
| 25/11/26 | The platform sign-in settings excluded only `/healthz`, so the public privacy and How It Works pages would have redirected to sign-in on Azure. | The routes worker noticed while listing public routes. | Public paths added to the exclusion list. |
| 25/11/26 | On the order detail page the digits rolled while the page slid in, so numbers moved twice. | Freezing the drill-in transition at 60 and 140 ms and looking at the frames. | A page that arrives by sliding does not roll its digits. |
| 25/11/26 | The travelling order title showed old and new text overlapping for the first third of the transition. | The same frame captures. | Earlier hand-over between the two titles. |
| 25/11/26 | At desktop width the outgoing page slid underneath the sidebar and showed through it. | Slowed Chromium captures at 1440 px. | The page layer is clipped to its column. |
| 25/11/26 | Clearing the "slid in" flag when the transition ended restarted the rise animation, a visible flicker. | A real-speed WebKit video. | The flag stays for the page's life. |
| 25/11/26 | The translucent popover let tiles behind it show through in WebKit. | Screenshot review. | Opaque surface over a scrim. |
| 25/11/26 | The browser test treated the inner spans of links as separate buttons and clicked them mid-test. | The test crashing with "execution context destroyed". | Inherited pointer cursors are ignored. |
| 25/11/26 | The popover repeated the role and customer already on the account button; two elements were misaligned by 12 px. | Desktop screenshot review. | Removed the repeat; aligned. |
| 25/11/26 | The first draft of the guide said the sign-in experiment would prove a visitor cannot forge the sign-in header; no such test exists. | Re-reading the draft against `infra/README.md`. | Replaced by the platform's documented behaviour, cited. |
| 25/11/26 | The README first claimed every change had an independent review before merge, which nothing in the repository shows. | Re-reading the draft. | It now states only what this log records. |
| 25/11/26 | The glossary said audit rows can never be changed, but the table owner could. | Re-reading against the grants. | "The portal's logins can add rows but none can change or delete them." |
| 25/11/26 | A line range in `explain-it.md` pointed past the end of a file. | A script that prints every cited range. | Corrected range. |
| 25/11/26 | `check.sh` hid the browser installer's output, so CI failed in under a second with no reason shown; the cause was `ubuntu-latest` moving to an Ubuntu release the pinned Playwright does not support. | The red main CI run, then a re-run with the output shown. | Installer output shown on failure; workflows pinned to `ubuntu-24.04`. |
| 25/11/26 | The infrastructure brief and scripts assumed App Service B1 was usable in UK South because the size was offered there; this subscription had a quota of zero App Service instances in that region. | The first real run of the experiment script. | Probed regions with throwaway plans; moved to UK West, which allowed B1. |
