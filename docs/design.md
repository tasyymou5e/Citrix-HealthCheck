# Design

One app container (Python 3.12, FastAPI) and one PostgreSQL container, started with `docker compose up -d --build`. The [check list](check-list.md) defines every check.

- Passwords and keys are made at the first start and live in Docker volumes, not in this folder.
- Saved accounts are encrypted with AES-256-GCM. The key has its own volume.
- A hash of the audit trail is written every day to the container log and to a separate volume.
- Results, trends and settings are in PostgreSQL. The page is plain HTML, CSS and JavaScript, with no build step.

## How a check reaches its target

| Target | Connection | Signs in as |
|---|---|---|
| Delivery Controllers, StoreFront, licence, PVS, VDA and Cloud Connector servers | WinRM (5985 encrypted, or 5986 with TLS). A script from `app/remote/`, read-only except `clean_containers.ps1`, runs there in Windows PowerShell 5.1 | The Windows account |
| Profile shares | SMB 3. Only the clean-up moves or deletes files | The Windows account |
| Monitor (Director) data | HTTP(S) OData on a controller | The Windows account |
| Citrix Cloud | HTTPS to Citrix's REST API | API client ID and secret |
| Latency probes | TCP connect from the container, or from a chosen Windows PC over WinRM | None, or the Windows account |

Citrix snap-ins are used where they already exist (on the controller and PVS server), so the container needs no Citrix software. Each server is contacted directly from the container, so there is no second hop and no CredSSP.

## Rules that every part follows

- Every check and every scheduled run is read-only on every target. Only a clean-up that a person previewed, chose and confirmed changes anything (see “Profile clean-up”).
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

## Profile clean-up

`app/cleanup.py` runs the jobs, `app/cleanup_work.py` holds the rules, and `app/connect/smb_clean.py` is the only code that moves or deletes a file on a share.

1. **Preview.** Only reads. Each item is `ready`, `kept` or `unknown`, always with a reason. Only `ready` can be chosen. A preview is good for 24 hours and for one clean-up.
2. **Confirm.** The person chooses items and types the verb and the number, such as `delete 12`. The server checks this again.
3. **Clean.** One item after the other. Links, signed-in users, accounts and age are looked at again right before each item. Every item is in the audit trail with its result.

| Clean-up | What it does | What protects people |
| --- | --- | --- |
| Caches | Empties a fixed list of cache folders in Citrix profiles | Only the contents of these folders. Files in use stay. Not while the person is signed in |
| Profiles of people who left | Moves a profile to `_Archived-profiles` on the same share. To delete it, it is moved there first and deleted there, so a profile with an open file is never half deleted | The directory must say that the account is disabled or gone, and the newest file must be older than the limit (90 days). "Not found" counts only when the whole forest was searched, it has no trusts outside, and at least half of the folders are known accounts |
| FSLogix containers | Shrinks containers with `diskpart` on the file server | Containers in use, attached, read-only, linked or with child disks are left alone. The disk is always detached again |

Who is signed in is read again when the answer is older than 15 seconds. It counts as not known when a session has no user name, when another saved site uses the same share (its sessions are not looked at), or when people are signed in but no folder has the name of one of them, because the folders may then be named after something else. This is compared again while cleaning, with all folders of the preview. Every name that a folder can stand for protects it: its own, those above it, and the SID.

If it is not known who is signed in, the person must state that nobody is, and this goes in the audit trail. If it was known at first and cannot be read later, the job stops.

Only one clean-up works at a time in the whole app, and a site cannot be deleted while it has one. If the database is away for a moment, writing is tried again. If it stays away, the clean-up stops, and what was done is kept and written later, and until then the site cannot be deleted. What was cut off is marked so, item by item, also in the audit trail.

`diskpart` gets 50 minutes for each container. Cancelling waits for the container in hand, because cutting it off would leave the disk attached and its user could not sign in. If the answer is lost, detaching is tried three times, and otherwise the page says to look on the file server. If the account is refused, it is not tried again, because that could lock it, and the page says to look. If the answer to a move is lost, the result names the place where the profile may be.

The check for FSLogix's own shrinking only reads. The settings in the guide (services, registry) are left to Group Policy.

Limits: containers with characters outside ASCII in their path are left out. A sign-in outside Citrix, such as a plain remote desktop, is not seen. A very short time remains between the last look at a folder and the change. An archived profile still takes up space.
