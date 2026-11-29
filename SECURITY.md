# Security policy

## What this project is

TrendCraft is a working demonstration of a multi-customer training portal, live at https://trendcraft.hu. Every customer, person, order and result in it is invented. It holds no real customer's data, and it is not offered as a service. How it protects the data it does hold is set out, with the code and tests that show it, in [`docs/security.md`](docs/security.md).

## Supported version

Only the latest commit on `main` is maintained, and the live site runs one commit at a time. To see which, open https://trendcraft.hu/healthz: the `version` field is the first seven characters of the running commit. Older commits get no fixes.

## Reporting a problem

The repository is private for now, so only people given access can see it or its issues, and GitHub's private vulnerability reporting is not available. Report a suspected vulnerability as an issue on this repository. There is no email address for reports.

A useful report says what you did, what you expected and what happened instead, and which address or commit you used. You will get an answer through the same report.

## Scope

In scope:

- the code in this repository;
- the live site at https://trendcraft.hu, used with your own account or signed out;
- one customer being able to see or change another customer's records, or anyone reaching a page they should not;
- the sign-in, the organisation allow-list, the optional password sign-in and the session cookies;
- the deployment scripts in `infra/`.

Out of scope:

- denial of service, load testing and automated scanning at volume;
- social engineering, and attacks on other people's accounts;
- findings in Microsoft Entra ID, Azure App Service, Azure Database for PostgreSQL, Azure Key Vault or Cloudflare themselves, which belong with those providers;
- the items already listed under "Known limits" in [`docs/security.md`](docs/security.md), unless you show a way they cause more harm than described there;
- missing hardening with no shown way to misuse it.

Please test only against data you can see as yourself, stop as soon as you have shown a problem, and do not keep or share any data you reach.
