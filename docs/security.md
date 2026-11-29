# How TrendCraft protects customer data

This page is for an engineer who wants to check the security of TrendCraft rather than take it on trust. Each section says what the system does and then lists where to look: the file and lines that do it, or the test that proves it. Every pointer has been opened and checked against the code at the commit that added this page. Where something is not done, it is said plainly, and the last section lists the known limits.

All data in TrendCraft is invented. Nothing here is a certification or an audit; no outside party has tested the system.

For the reasoning behind the database design, read [`database.md`](database.md). For the questions a reviewer usually asks first, read [`explain-it.md`](explain-it.md).

---

## 1. Customers are kept apart by the database

Every customer table carries a `customer_id`, has row-level security switched on and forced (so even the table owner is filtered), and has exactly one policy for the app's login. That policy lets a row through only when its `customer_id` equals `current_customer_id()`, a helper that reads one transaction-scoped setting and turns an unset or empty value into NULL, which matches no row. The app's queries are deliberately written without a customer filter: the database applies it to every query, including ones not yet written.

There are three roles. `portal_owner` owns the tables. `portal_app` is the web app's login: it owns nothing, is not a superuser and cannot bypass row-level security; it may only read customer tables, add audit rows, record its own sign-in and change its own chosen customer. `portal_ops` cannot log in, has an allow-all policy on each customer table and on the user, membership and sync tables for staff work and the sync, and may only read and add audit rows (see section 4).

For each request the app opens one transaction, names the caller with `app.user_key`, reads the caller's own membership rows and only then sets `app.customer_id`, both with `set_config(..., true)` so they end with the transaction. The customer always comes from the membership table, never from the browser. A person with several customers chooses one, and that choice is stored on their own user row behind a foreign key to their memberships, so the database refuses a customer they do not belong to. When a pooled connection is returned it is reset and checked to be acting as `portal_app` again, or thrown away.

The build check reads the migrated database's own catalogue and fails, naming the object, if any of its 18 rules is broken: a table without forced row-level security or without the exact customer policy, an extra policy that reaches `portal_app`, a portal role that is a superuser or has BYPASSRLS, a function that runs with its owner's rights, a write grant beyond the expected ones, and so on. Every table not on a four-name allow-list (plus the migration record) is treated as a customer table. It runs in `./check.sh` and against the production database in every deployment.

The tests cannot pass on an empty table: each per-table isolation test first proves the other customer has rows there. The build check is itself tested against 66 deliberately broken copies of the schema (mutation tests), and must name each defect. The web routes are read from the running app, and a route that is neither public nor covered by an isolation case fails the suite.

Where to look:

- `migrations/0002_isolation.sql` lines 10-12 (`current_customer_id`), lines 33-38 (`customers_customer_isolation`; each of the eight customer tables repeats the same statements), lines 101-111 (`app_users_own_row_read`, the own-row policies and column grants) and lines 123-129 (`audit_app_insert_only`).
- `migrations/0003_several_memberships.sql` lines 27-30 (`app_users_chosen_customer_is_a_membership`).
- `app/cli.py` lines 40-50 (`NOSUPERUSER NOBYPASSRLS`) and lines 61-66 (`INHERIT FALSE, SET TRUE`).
- `app/db.py` lines 114-135 (`identify_user_in_transaction`), lines 145-155 (`customer_request`) and lines 83-91 (`reset_connection_on_return`).
- `checks/build_check.py` lines 12-17 (`ALLOW_LIST`), lines 136-144 (`every_table_has_row_level_security_enabled_and_forced`) and lines 423-442 (`RULES`).
- `check.sh` lines 87-88 (`checks.build_check`).
- `infra/deploy.sh` line 346 (`checks.build_check`).
- `tests/db/test_build_check.py` lines 11-126 (`DEFECTS`) and line 194 (`test_the_build_check_names_each_defect`).
- `tests/db/test_db_isolation.py` lines 93-102 (`b_has_rows`), line 104 (`test_customer_a_reads_none_of_customer_bs_rows`), line 118 (`test_customer_a_cannot_insert_update_or_delete_customer_bs_rows`), line 204 (`test_the_table_owner_sees_nothing_without_portal_ops`) and line 289 (`test_unassigned_user_after_a_member_on_the_same_pooled_connection_sees_nothing`).
- `tests/web/test_route_isolation.py` line 104 (`test_route_is_public_or_isolated`).

## 2. Identity is two IDs from Microsoft sign-in

Microsoft sign-in is handled by App Service authentication, which passes the signed-in person to the app in the `X-MS-CLIENT-PRINCIPAL` header. The app takes exactly two values from it: the organisation (tenant) ID and the account (object) ID. Both must be strict UUIDs, the all-zero ID is refused, a header over 32,768 characters is refused before it is decoded, and two different values for the same claim are refused rather than one being picked.

A name in the header is used only as display text. An email address or user principal name is never read for identity, so changing a person's name or email does not change who they are to the portal. The user table holds the two IDs, the first and last visit, the staff flag, the contractor mark and the chosen customer, and nothing else about the person.

The local identity stand-in used for development refuses to start on App Service.

Where to look:

- `app/identity.py` lines 20-21 (`TENANT_CLAIMS`), lines 58-67 (`read_identity_from_header`), lines 121-139 (`one_uuid_claim`, `clean_uuid`), line 74 (`MAX_HEADER_CHARS`) and lines 182-188 (`refuse_to_start_if_shim_is_unsafe`).
- `migrations/0001_tables.sql` lines 116-126 (`app_users`).
- `tests/auth/test_identity.py` line 173 (`test_email_and_upn_never_become_the_identity`), line 179 (`test_changing_name_and_email_does_not_change_the_identity`), line 255 (`test_conflicting_duplicate_tenant_is_refused`) and line 291 (`test_oversize_header_is_refused_before_decoding`).

## 3. Only allowed organisations get in

`PORTAL_ALLOWED_TENANTS` lists the organisation IDs that may use the portal. Empty or unset means nobody. A person from any other organisation, however validly signed in, gets the refusal page and the refusal is written to the audit log. A person from an allowed organisation who has no membership yet gets the "not yet assigned" page, also audited, and can reach no customer data.

Where to look:

- `app/identity.py` lines 163-171 (`allowed_tenants`, `tenant_is_allowed`).
- `app/web/gate.py` lines 32-41 (`signed_in_caller`) and lines 44-54 (`run_customer_request`).
- `infra/environments.sh` lines 152-155 (`PORTAL_ALLOWED_TENANTS`, set from the operator's environment and not printed).
- `tests/auth/test_identity.py` line 318 (`test_empty_or_unset_allow_list_allows_nobody`).
- `tests/web/test_request_flow.py` line 144 (`test_refused_tenant_gets_the_403_page_and_an_audit_row`) and line 155 (`test_unassigned_user_sees_only_the_unassigned_page_and_is_audited`).

## 4. Staff see every customer without bypassing row-level security

Staff pages and the sync run as `portal_ops`, which has its own named allow-all policy on each customer table and on the user, membership and sync tables, and may only read and add audit rows. It is an ordinary policy, not a bypass, and the role has no BYPASSRLS attribute. `portal_app` is granted `portal_ops` without inheritance, so it holds none of that role's rights until it switches, and the app switches only with `SET LOCAL ROLE`, which ends with the transaction. The app checks the staff flag before switching. `portal_app` cannot set the staff flag or a membership itself: its write grants on the user table cover only the two ID columns, `last_seen` and the chosen customer.

A signed-in person who is not staff and opens a staff page gets the not-found page, as if the route did not exist, and the attempt is audited. Staff forms also require a same-origin request (section 6).

Where to look:

- `migrations/0002_isolation.sql` line 37 (`customers_ops_all`) and line 110 (`GRANT SELECT, INSERT (tenant_id, object_id), UPDATE (last_seen)`).
- `migrations/0003_several_memberships.sql` line 35 (`GRANT UPDATE (chosen_customer_id)`).
- `app/db.py` lines 196-221 (`switch_to_ops_role`, `staff_transaction`, `ops_transaction`).
- `app/web/gate.py` lines 68-76 (`staff_caller`) and lines 84-89 (`staff_form_caller`).
- `checks/build_check.py` lines 197-198 (`portal_memberships_are_only_the_explicit_switch_to_ops`) and line 291 (`no_portal_role_is_superuser_or_bypasses_row_level_security`).
- `tests/db/test_db_isolation.py` line 251 (`test_portal_app_cannot_set_its_own_staff_flag_or_membership`) and line 323 (`test_ops_role_ends_with_the_transaction_before_pool_reset`).
- `tests/db/test_audit.py` line 97 (`test_staff_transaction_refuses_a_non_staff_user`).
- `tests/web/test_request_flow.py` line 332 (`test_non_staff_probe_writes_an_audit_row`).

## 5. Optional password accounts

Besides Microsoft sign-in, the portal can accept password accounts at `/owner/sign-in`. They are off unless configured: without a valid `PORTAL_OWNER_AUTH` setting the form answers not found and no session cookie is accepted. The setting is a Key Vault reference, so the account definitions live only in the vault. It holds a shared 32-byte session-signing key and one or more accounts, each with a username, a 16-byte salt, a 32-byte scrypt hash of the password and the organisation and account IDs the account acts as. A setting with a missing, extra, repeated or malformed field is treated as no setting.

A password account is not a back door. Once signed in, it is an ordinary portal identity made of those two IDs, and it passes through the same allow-list, membership and staff checks as a Microsoft sign-in. It gets no Microsoft account photo. The same rules apply to every configured account.

Sign-in checks:

- the form must come from the same origin, be `application/x-www-form-urlencoded`, be at most 4,096 bytes and hold exactly a username and a password of bounded length;
- the password is checked with scrypt (N = 32768, r = 8, p = 1), comparing username and hash in constant time, with at most two checks running at once. An attempt that finds both busy waits for a free one on the event loop, holding no worker thread, for up to about two seconds; if none frees in that time, or eight attempts are already waiting, it is refused and counted exactly like a wrong password;
- an attempt limiter allows 5 attempts per address in 15 minutes; a successful sign-in does not count. On App Service the address is taken from the platform's `Client-IP` header, never from forwarded headers.

The session is a cookie named `__Host-portal-owner`: `Secure`, `HttpOnly`, `SameSite=Strict`, path `/`, valid for up to three hours from sign-in and never renewed. Its HMAC-SHA256 signature binds the issue time and a random nonce to the account's username, IDs, salt and password hash. Changing a password ends that account's sessions. Changing the shared key or deploying a new signature version ends all earlier password sessions. The app ignores cookies that are tampered with, expired, dated in the future or signed for another configuration. Signing out deletes the cookie.

Where to look:

- `app/owner_auth.py` lines 23-33 (`LIFETIME`, `ATTEMPT_LIMIT`, `HASH_SLOTS`, `HASH_WAIT`, `MAX_WAITING`), lines 78-106 (`config`), lines 109-117 (`_signature`), lines 125-142 (`session_identity`), lines 145-171 (`client_address`), lines 174-191 (`allow_attempt`), lines 210-223 (`account_for`), lines 226-291 (`HashSlots`) and lines 299-315 (`check_password`).
- `app/web/routes/public.py` lines 51-54 (`owner_sign_in_page`), lines 57-92 (`owner_sign_in`) and line 47 (`delete_cookie`).
- `app/web/gate.py` line 34 (`session_identity`).
- `infra/sign-in.sh` lines 62-72 (`check_owner_reference`).
- `tests/auth/test_owner_auth.py` line 38 (`test_owner_sign_in_is_opt_in_and_same_origin`), line 52 (`test_invalid_configuration_keeps_owner_sign_in_disabled`), line 75 (`test_login_issues_secure_cookie_and_logout_removes_it`), line 92 (`test_tampered_expired_and_reconfigured_cookies_are_rejected`), line 124 (`test_owner_login_keeps_membership_and_staff_checks`), line 151 (`test_limiter_refuses_repeated_password_attempts`) and line 158 (`test_azure_rate_limit_uses_client_ip_and_ignores_forwarded_addresses`).

## 6. Request handling

Form posts to the organisation switcher and the two staff access forms are read with a 64 KiB cap before any parser sees them; a larger body gets 413. The password form has its own 4,096-byte cap.

Every form that changes something checks that the request is same-origin: it needs `Origin` matching the site's own scheme, host and port exactly, or, when no `Origin` is sent, `Sec-Fetch-Site: same-origin`; any other `Sec-Fetch-Site` value is refused. A cross-site staff post is refused, audited and changes nothing. The password session cookie is also `SameSite=Strict`.

Every response, error pages and the 413 included, carries a Content Security Policy that allows only the site's own scripts, images, fonts and form targets and no framing, plus `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, a strict referrer policy and a permissions policy that turns off camera, microphone and location. The templates contain no inline script or event handler. Signed-in pages are sent `private, no-store`. Record IDs containing control characters are refused before anything is written. The automatic API documentation pages are switched off.

On Azure the web app accepts HTTPS only, with TLS 1.2 as the minimum and FTPS switched off, and the sign-in settings require HTTPS.

Where to look:

- `app/web/middleware.py` lines 16-17 (`FORM_BODY_LIMIT`), lines 20-60 (`FormBodyLimit`) and lines 65-73 (`SECURITY_HEADERS`).
- `app/web/gate.py` lines 92-108 (`is_same_origin`) and lines 118-120 (`reject_control_ids`).
- `app/web/routes/account.py` lines 61-64 (`is_same_origin`).
- `app/web/render.py` line 18 (`NO_STORE`).
- `app/main.py` line 56 (`openapi_url=None`).
- `infra/environments.sh` lines 145-147 (`--min-tls-version 1.2`, `--https-only true`).
- `infra/authsettings.json` line 47 (`requireHttps`).
- `tests/web/test_request_flow.py` line 31 (`test_form_body_limit_counts_streamed_bytes_before_parsing`), line 373 (`test_cross_site_staff_posts_are_refused_and_change_nothing`) and line 419 (`test_signed_in_pages_carry_private_no_store`).
- `tests/web/test_request_hardening.py` line 31 (`test_every_kind_of_response_carries_the_security_headers`) and line 54 (`test_the_templates_have_no_inline_script_or_event_handler_for_the_policy_to_block`).

## 7. Secrets

No password, key or connection string is in the repository. The database connection strings are made with random passwords by the build script, stored straight into Key Vault and never printed. The web app reads its secrets through Key Vault references in its settings: `DATABASE_URL` and the sign-in client secret, each through a role assignment scoped to that one secret rather than to the vault, and `PORTAL_OWNER_AUTH` when password accounts are configured. The vault uses role-based access. Script steps that handle a secret or an address print their output only through a filter that hides IDs, connection strings, host names and addresses. `.env` files are ignored by git.

Where to look:

- `infra/environments.sh` lines 109-130 (`store_database_urls_once`), lines 266-280 (`give_app_its_database_url`) and lines 78-79 (`--enable-rbac-authorization true`).
- `infra/sign-in.sh` lines 99-104 (`Key Vault Secrets User`) and lines 62-72 (`PORTAL_OWNER_AUTH`).
- `infra/lib.sh` lines 34-46 (`redact`) and lines 50-62 (`run_redacted`).
- `.gitignore` lines 4-5 (`.env`).

## 8. The audit log

The audit log records: a refused organisation, a visit by someone not yet assigned, a request for an order that is not found (whether unknown or another customer's), staff membership changes and refused staff attempts, organisation switches and refused switches, contractor marks, and data syncs. Each row has the time, the event, the outcome, the two IDs, the customer being worked in, the route pattern (for example `/orders/{order_id}`, not the address typed) and, where relevant, the ID that was asked for, cut to 200 characters and dropped if it holds control characters.

Refusals are written in their own short transaction after the request's transaction has ended, so a rolled-back request does not take its audit row with it. Staff changes write their audit row in the same transaction as the change, so both happen or neither does. `portal_app` may add rows but cannot read them; only `portal_ops` reads them, on the staff page. No role has a policy that allows updating or deleting a row.

What it deliberately does not record: names, email addresses, IP addresses, browser details, query strings, or ordinary successful page views. A test pins the table's exact columns.

Where to look:

- `migrations/0001_tables.sql` lines 135-148 (`CREATE TABLE audit`).
- `migrations/0004_contractor_mark.sql` lines 21-24 (`audit_event_check`).
- `app/db.py` lines 16-17 (`AUDIT_EVENTS`) and lines 228-248 (`write_audit`, `insert_audit`).
- `app/web/gate.py` lines 26-29 (`route_of`).
- `tests/db/test_audit.py` line 28 (`test_audit_row_survives_a_rolled_back_request_transaction`), line 58 (`test_portal_app_can_write_audit_but_cannot_read_it`) and line 76 (`test_audit_keeps_no_names_emails_or_addresses`).

## 9. Account photos and directory portraits

The account photo in the corner of each page is the signed-in person's own Microsoft profile photo. App Service authentication keeps the session's tokens in its token store and passes the delegated Microsoft Graph token (scope `User.Read`) to the app with each request. The server sends it to one fixed Graph address, never to anything built from the request, and never puts it in a response, a cookie or a log line. The reply is served only if it is a whole JPEG or PNG of at most 256 KiB whose bytes agree with the declared type. The photo is not stored by the portal. The browser may keep it privately for an hour, at an address derived from that session's token, which another session cannot use. Password accounts never get a photo.

The portraits on the People page belong to the invented learners and contacts. An operator copies their names and portraits from directory accounts made for them in the home Microsoft directory, using `tools/directory_profiles.py` with their own Azure command-line sign-in; the portal itself holds no Graph credential for this. The portraits are stored on each `people` row, which is a customer table under the same isolation as everything else, limited to 256 KiB of JPEG or PNG by the schema, and served with the same not-found answer for another customer's person as for an unknown one.

Where to look:

- `app/profile_photo.py` lines 24-28 (`GRAPH_HOST`), lines 68-79 (`checked_photo`), lines 111-148 (`fetch_from_graph`) and lines 203-212 (`photo_session_tag`).
- `app/web/routes/account.py` lines 38-53 (`my_photo`).
- `app/web/render.py` line 139 (`OWN_PHOTO_HEADERS`).
- `infra/authsettings.json` line 35 (`User.Read`) and lines 41-42 (`tokenStore`).
- `migrations/0005_directory_profiles.sql` lines 16-21 (`people_directory_photo`).
- `app/web/routes/people.py` lines 315-328 (`person_photo`).
- `tools/directory_profiles.py` lines 1-3 (`never receives a Graph credential`).
- `tests/auth/test_profile_photo.py` line 133 (`test_nothing_from_the_request_changes_where_the_call_goes`) and line 144 (`test_another_session_cannot_use_the_old_photo_address`).
- `tests/web/test_route_isolation.py` lines 190-205 (`check_person_photo_route`).

## 10. Cloudflare in front of App Service

The public address, https://trendcraft.hu, is served through the Cloudflare proxy, which passes requests on to the App Service web app. Cloudflare's own settings (TLS, caching, firewall and rate-limit rules) are made in its dashboard and are not in this repository, so they are not claimed here. Because App Service sees Cloudflare's addresses, the password attempt limiter counts per Cloudflare address, not per visitor; the attempt limiter deliberately ignores `X-Forwarded-For` and reads only the platform's `Client-IP` header.

Where to look:

- `infra/README.md`, section "Custom domain and certificate", which describes the proxy and the direct App Service address.
- `app/owner_auth.py` lines 145-151 (`client_address`).
- `tests/auth/test_owner_auth.py` line 158 (`test_azure_rate_limit_uses_client_ip_and_ignores_forwarded_addresses`).

## 11. Dependencies

Every package named in `requirements.txt` and `requirements-dev.txt` is pinned to an exact version. The deployment package is built with binary wheels only, for the exact Linux and Python version the web app runs, so nothing is compiled on the server. The TypeScript checker used by `./check.sh` is pinned to one version. Licences are listed in [`../THIRD-PARTY-NOTICES.md`](../THIRD-PARTY-NOTICES.md).

Where to look:

- `infra/build-zip.sh` lines 51-54 (`--only-binary=:all:`).
- `check.sh` line 46 (`typescript@5.9.3`).

## Known limits

These are true of the current system and are not hidden by anything above.

- **The App Service address answers directly.** Anyone who knows the `azurewebsites.net` name can reach the web app without passing through Cloudflare. Restricting the origin to Cloudflare, with authenticated origin pulls, is not built.
- **The app trusts the platform's sign-in header.** It does not verify a Microsoft token itself; it relies on App Service authentication being switched on in front of it. The settings that switch it on are in `infra/authsettings.json` and `infra/sign-in.sh`.
- **The staff switch is checked in application code.** `portal_app` is allowed to switch to `portal_ops`, and the app does so only after checking the staff flag. A flaw that let someone run their own SQL as `portal_app` could make that switch. The build check keeps the grant exactly as narrow as described, but cannot remove this.
- **Password sessions cannot be revoked one at a time.** The session is a signed cookie with no server-side record. Signing out deletes it from that browser, but a copy stays valid for up to three hours after it was issued. Changing the account's password or signing key ends all of that account's sessions.
- **The attempt limiter is simple.** It is held in the memory of the one web worker, so it resets when the app restarts, and behind Cloudflare it counts per Cloudflare address. Password accounts have no second factor. Microsoft sign-in uses whatever multi-factor policy the person's own organisation sets.
- **The audit log has no automatic expiry.** Nothing in the code deletes old rows. The owner role, which runs migrations, could still change the table.
- **The database connection is encrypted but the server certificate is not verified.** The connection strings use `sslmode=require` (`infra/environments.sh`, `store_database_urls_once`), not `verify-full`.
- **The database has a public address.** The scripts open its firewall only to the web app's outbound addresses and, during a deployment, to a temporary rule for the operator's machine, but it is not on a private network. The app logs in with a password, not a managed identity.
- **The web app sends no `Strict-Transport-Security` header itself**, and its Content Security Policy allows inline styles (`'unsafe-inline'` in `style-src`).
- **Only direct dependencies are pinned.** Packages pulled in by them are resolved at build time and are not pinned or hash-checked. Nothing scans dependencies for known vulnerabilities automatically.
- **No outside testing.** There has been no penetration test and no external review of this system.
