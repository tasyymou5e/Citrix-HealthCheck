# Design

One app container (Python 3.12, FastAPI) and one PostgreSQL container, started with `docker compose up -d --build`. The [check list](check-list.md) defines every check.

- Passwords and keys are made at the first start and live in Docker volumes, not in this folder.
- Saved accounts are encrypted with AES-256-GCM. The key has its own volume.
- A hash of the audit trail is written every day to the container log and to a separate volume.
- Results, trends and settings are in PostgreSQL. The page is plain HTML, CSS and JavaScript, with no build step.

## How a check reaches its target

| Target | Connection | Signs in as |
|---|---|---|
| Delivery Controllers, StoreFront, licence, PVS, VDA and Cloud Connector servers | WinRM (5985 encrypted, or 5986 with TLS). A read-only script from `app/remote/` runs there in Windows PowerShell 5.1 | The Windows account |
| Profile shares | SMB 3 | The Windows account |
| Monitor (Director) data | HTTP(S) OData on a controller | The Windows account |
| Citrix Cloud | HTTPS to Citrix's REST API | API client ID and secret |
| Latency probes | TCP connect from the container, or from a chosen Windows PC over WinRM | None, or the Windows account |

Citrix snap-ins are used where they already exist (on the controller and PVS server), so the container needs no Citrix software. Each server is contacted directly from the container, so there is no second hop and no CredSSP.

## Rules that every part follows

- Read-only on every target.
- A value that could not be read is `unknown`. It is never green, zero or left out.
- The password is tried on one server first. If refused, the run stops there, so one mistake is one failed logon, not one per server. Two refusals in 60 minutes block that account until the hour has passed.
- Secrets never appear in script text, arguments, environment variables, the database in clear, logs, audit entries, errors or API responses.
- A saved account is tied to its site's targets. Changing any target or connection setting means entering the password again.
- The page is published on `127.0.0.1` only. There is no login. Requests with a foreign `Host` or `Origin` are refused.
- Docker hides the visitor's real address, so the audit trail also records an optional operator name. It is stated by the person, not verified, and is labelled that way.
- A **Sample data** site type lets the app be tried without Citrix. Its pages and reports are marked as sample data.
- The public scripts that inspired the checks (named in the [check list](check-list.md)) are evidence only. Their code is not copied.

## Limits

- WinRM must be enabled on the servers and reachable from this computer. Reading most server values needs local administrator rights there.
- The computer running Docker must be able to resolve and reach the Citrix network (VPN included). `APP_DNS` in `.env` can name a DNS server.
- Trends are collected only while the containers are running.
- Not tested against a live Citrix site, cloud tenant, licence server or PVS farm; see the README.
