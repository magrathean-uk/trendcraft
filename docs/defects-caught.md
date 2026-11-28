# Defects caught during the build

The code was written by AI coding agents. These are the defects they introduced that the checks or a review caught before release, and how each was caught. Every fix came with a test or a broken copy of the database that the checks must now catch.

| Area | What went wrong | How it was caught | Fix |
|---|---|---|---|
| Identity | The UUID check used `^...$`, and Python's `$` also matches before a trailing newline, so an ID with a newline passed. | A parametrised test of non-UUID values. | `re.fullmatch`. |
| Identity | A Microsoft Graph permission ID was written from memory and was wrong. | A read-only query of Microsoft Graph before any script used it. | IDs read from Graph; the script re-checks them on every run. |
| Isolation | The build check passed when a customer table's isolation policy was dropped, and so did the isolation tests, because forced row-level security with no policy shows nothing. | An independent review that deliberately dropped one policy. | Every customer table must have exactly the pinned policy for every command. |
| Isolation | The build check ignored policies reaching the app login through another role; such a role let one customer read six of another's orders. | The same review. | Policies are checked for every role the app login inherits. |
| Isolation | The write-isolation test could not see an over-open update or delete policy, because its statements filtered by customer and so pulled in the read policy. | The same review. | Unfiltered update and delete as customer A, with customer B's rows fingerprinted before and after. |
| Isolation | The first database suite could not detect forced row-level security being removed, because the app role owns no tables. | Removing it from one table while proving the tests are not vacuous. | A per-table test that the owner sees nothing without the staff role. |
| Isolation | The sync's change summary, which names other customers' records, was readable from any customer request. | An independent review. | A column-level grant: the app login reads only the sync time. |
| Isolation | Further checks still passed with their safeguard removed: altered policy expressions, extra role hops, dropped composite foreign keys, look-alike schemas and an audit read policy. | An independent review, each item re-checked by a separate reader. | Each gap reproduced, then closed with a new rule or a broken database copy. |
| Requests | A NUL character in an ID gave a 500 instead of the same 404 as any missing record, and staff addresses with a trailing slash redirected. | The same review. | Control characters get the standard 404 before any write; the app no longer redirects trailing slashes. |
| Requests | The sync timer's shutdown closed the connection pool while the start-up sync was still running. | "PoolClosed" in the server log during a local page walk. | Shutdown waits up to ten seconds for the timer. |
| Requests | Large test quantities would have overflowed the 32-bit order total into a 500. | Reading the query before running it. | Totals computed as bigint. |
| Releases | The release smoke test compared the version setting the script had just written with itself, so an old build still running passed. | A release that reported a new commit while serving older code. | The app reports the commit from a file inside the uploaded zip; the upload empties the web root first. |
| Releases | The release script migrated from the working tree and zipped whatever `HEAD` was later, so a `main` that moved mid-run could ship other files. | An independent review. | The commit is pinned once and exported; everything runs from the export. |
| Releases | The firewall cleanup forgot its rule before deleting it, so a failed delete could leave the database open. | An independent review. | State kept until a listing confirms the rule is gone, with bounded retries and a loud last line. |
| Releases | `check.sh` ran all dry runs in one block that switched off error stopping, so an early failure was hidden by a later success. | Breaking one script on purpose. | Each dry run is checked on its own. |
| Releases | A dry run printed part of a placeholder connection string as a password. | Reading the dry-run output as an operator would. | Placeholders masked. |
| Interface | The phone tab bar was translucent enough for page text to be read through it. | An independent look at the phone screenshots. | Near opaque, plus a browser check on its opacity. |
| Interface | Help page examples were copied from one customer's records, so other customers and the public page saw that customer's references. | An independent review. | Made-up examples; a test checks every customer's help pages against both snapshots. |
| Interface | A visually hidden table on Reports widened the phone page. | The browser suite's sideways-scroll check. | Hidden through a wrapper. |
| Documents | Five of six line pointers in `explain-it.md` had drifted onto unrelated code. | An independent review following each pointer. | Each pointer names what it lands on, and `checks/explain_it_pointers.py` fails the build otherwise. |
| Documents | The documents claimed more than the code did, such as an audit page with "every refusal". | An independent review reading each sentence against the code. | Each sentence narrowed to what the code does; the README gained its known limits. |
