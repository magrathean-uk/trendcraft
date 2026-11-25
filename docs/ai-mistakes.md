# Mistakes the agents made

Every real defect an agent introduced while building this, and how it was caught. Newest last.

| Date | What went wrong | How it was caught | Fix |
|---|---|---|---|
| 25/11/26 | The UUID check used `^...$`; Python's `$` also matches before a trailing newline, so `"<uuid>\n"` passed as a tenant ID. | The agent's own parametrised test of non-UUID values. | `re.fullmatch`. |
| 25/11/26 | The Graph permission ID for `email` was written from memory and was wrong. | A read-only query of Microsoft Graph before any script used it. | IDs read from Graph; the script re-checks them on every run. |
| 25/11/26 | A test meant to sit just under the header size limit built a header over it. | First test run. | Smaller padding. |
