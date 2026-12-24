# Citrix HealthCheck

A small web app that checks a Citrix site, on your own servers or in Citrix Cloud, and keeps the results so you can see trends over time. It runs in Docker on your computer. Its checks only read from your servers. One page, **Clean up**, can change something: it empties caches, archives or deletes profiles of people who left, and shrinks FSLogix containers, and only after a preview that you confirm.

It covers Delivery Controllers, StoreFront, licensing, machines, stuck sessions, Citrix Provisioning, user profiles (FSLogix and Citrix), network, logons and session hosts. The [check list](docs/check-list.md) names every check.

## Start

You need Docker: Docker Desktop on Windows or Mac, or Docker Engine 28 or newer with Compose 2.20 or newer on Linux. Older engines can let other computers on the same network reach the page. [Git](https://git-scm.com/downloads) is optional. The first start needs about 2 GB of disk space and takes a few minutes.

1. Download the app. With Git:

   ```shell
   git clone https://github.com/tasyymou5e/Citrix-HealthCheck.git citrix-health
   ```

   ```shell
   cd citrix-health
   ```

   Without Git, download the ZIP, unpack it and open a terminal in the unpacked folder.

2. Start it:

   ```shell
   docker compose up -d --build
   ```

Open <http://127.0.0.1:8090>. There is no login: see [Who can open it](#who-can-open-it). Passwords and keys for the database are made at the first start. To look around without Citrix, choose **Sites**, **Add a site**, **Sample data**. Docker starts the app again after a restart of the computer, unless you stopped it.

To stop it and keep all data:

```powershell
docker compose stop
```

`docker compose down -v` deletes all sites, results and keys. There is no way back without a backup.

To update, make a [backup](#backup), get the new version and start again. Your data is kept:

```shell
git pull
```

```shell
docker compose up -d --build
```

Without Git, download the new ZIP, unpack it to a new folder, copy your `.env` and certificate folder into it if you made them, and run the last command there.

If port 8090 is in use, set `APP_PORT` as described under [Settings](#settings-in-env).

## Tell it where your Citrix servers are

Choose **Sites**, then **Add a site**.

| Field                                    | What to enter                                                                                                          |
| ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| Delivery Controllers                     | One name per line. The next one is used when the first cannot be reached.                                              |
| Citrix Director OData address            | Leave empty to try the controllers in turn. A bare server address is enough: `/Citrix/Monitor/OData/v4/Data` is added. |
| StoreFront, licence, Provisioning server | Only those you want checked.                                                                                           |
| Profile shares                           | `\\server\share`, one per line.                                                                                        |
| Addresses to connect to, or to ping      | For the network trend. For example NetScaler, StoreFront, Cloud Connectors or an Epic server.                          |
| Test from these Windows PCs              | For example a PC in a clinic. Leave empty to test from the computer that runs Docker.                                  |
| Time zone                                | The site's own zone. It is used for shift changes, schedules and reports.                                              |
| Citrix Cloud                             | Customer ID, region and Cloud Connectors. The account is an API client ID and secret from the Citrix Cloud console.    |

Choose **Test servers** beside the save button to try the account and every server and address before you save. When all of them work you see a green check box. Otherwise a window lists what does not work, why, and what to do. The green check means that the account was accepted and everything answered. It does not prove that the account may read Citrix: the first run shows that. Addresses that you test from Windows PCs are tried from those PCs, which needs the Windows account. To try the app without Citrix, choose **Sample data** as the kind of site.

## The account

There is no login for the app itself. Choose **Working as** at the foot of the menu to enter your name for the audit trail and, if you like, a domain or service account for the Citrix servers. It need not be the account that is signed in to this computer. Runs, connection tests and profile reads then use it, so you type the password once. You can also enter an account for each run. **Test account** in the same window tries the account on one server: the first of a site that answers, or one that you name.

The account under **Working as** stays in that browser tab only. It is forgotten when you reload or close the page, after 60 minutes without use, or when a server refuses it. Do not let the browser save it. A password is only stored if you choose to save it for a site, and then it is encrypted. A saved password is only sent to the servers that are saved: after a change in the form, type it again to test, or save first. Schedules need a saved account. Citrix Cloud needs an API client instead of a Windows account.

The account needs:

- a Citrix administrator role that can read, such as **Read Only Administrator**;
- on the servers, usually local administrator rights, for services, events and counters. Remote management (WinRM) must be on, port 5985 or 5986;
- on profile shares, the right to list folders (SMB, port 445).

**Lockout protection:** the password is tried on one server first. If it is refused, the run stops. After two refusals within 60 minutes the app does not use that account again until the hour has passed. An account under **Working as** is then kept, and the menu shows until when it is not tried. You can change both numbers in **Settings**.

## Results

- **Not known** means the app could not read it. It is never shown as OK or as zero.
- Reports download as `.html` and `.docx`, for one run or for a period. User names can be hidden.
- **Schedules** collect trends and run checks. They work only while the app is running.
- The **audit trail** records every run, change, download and use of an account. **Verify the trail** shows whether an entry was changed. The name in an entry is what the person typed; it is not checked.
- Ping and TCP connection times are measured. UDP speed is not, because there is no general way to time it. Whether a session uses UDP is read for each session.

## Check FSLogix on a host

[FsLogix.Health](https://github.com/tasyymou5e/FsLogix.Health) is a separate PowerShell tool that checks FSLogix on a Windows computer. This app does not download or run it. The page **Guidance**, **Check FSLogix on a host** has the link and the commands to get and start it.

## Who can open it

The page is only available on this computer. Anyone who can use this computer can use the app and its saved accounts, because there is no login. Do not publish the port to your network.

## Settings in `.env`

Copy `.env.example` to `.env` to change these, then run `docker compose up -d`.

| Name             | Use                                                                                                                                                        |
| ---------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `APP_PORT`       | Port of the web page. Default 8090.                                                                                                                        |
| `APP_DNS`        | Address of a DNS server that knows your Citrix servers, if Docker cannot find them.                                                                        |
| `CA_DIR`         | Folder with your own certificate authorities, as PEM text in `.pem`, `.crt` or `.cer` files. Begin with `./` or give the full path, for example `./certs`. |
| `DATABASE_URL`   | A hosted PostgreSQL database, without the password. It must contain `sslmode=verify-full`.                                                                 |
| `LOCAL_DATABASE` | Set to `0` with a hosted database, so the local one does not start.                                                                                        |

The password of a hosted database is typed in once and is not kept in `.env`:

```powershell
docker compose run --rm init python tools/init.py hosted-password
```

## Logs

The app keeps a log of its own work on this computer: runs, each call to a server, sign-ins, planned work and faults. Open the page **Logs** to read, filter, sort and download it. Click a column heading to sort. The log stays readable when the database does not answer; you can also download it then, and the log itself notes the download, as the audit trail cannot. Clearing it needs the database.

Under **Settings**, **Logs** you can turn the verbose log off, and set how many days and how many megabytes to keep (14 days and 200 MB at first). The oldest entries go first. A damaged log file is set aside in the log folder until it is that old or the space is needed. Clearing the log deletes it too.

The log holds the names of servers, sites and accounts, so look through a download before you give it to someone. It holds no passwords, secrets or tokens, and no names of single profile folders.

## Backup

This stops the app, copies the database, keys, audit marks, reports and logs to `backup\citrix-health.tgz`, and starts it again. The file holds the keys to saved passwords, so keep it as safe as a password. With a hosted database the file does not hold the sites and results: back up that database with your provider at the same time. Copy `.env` and your certificate folder yourself.

On Windows, run these commands in PowerShell. In Git Bash, first run `export MSYS_NO_PATHCONV=1`. On Linux the file belongs to root, so use `sudo` to copy or delete it.

```powershell
docker compose stop
```

```powershell
docker run --rm -v citrix-health_db-data:/v/db-data:ro -v citrix-health_owner-secret:/v/owner-secret:ro -v citrix-health_app-secret:/v/app-secret:ro -v citrix-health_app-keys:/v/app-keys:ro -v citrix-health_anchors:/v/anchors:ro -v citrix-health_reports:/v/reports:ro -v citrix-health_logs:/v/logs:ro -v "${PWD}/backup:/out" postgres:18-alpine sh -c 'umask 077 && tar czf /out/citrix-health.tgz -C /v .'
```

```powershell
docker compose start
```

To restore on a computer where the app has not run yet, put the file in `backup` in this folder and run these two commands, then start the app:

```powershell
docker compose create --build
```

```powershell
docker run --rm -v citrix-health_db-data:/v/db-data -v citrix-health_owner-secret:/v/owner-secret -v citrix-health_app-secret:/v/app-secret -v citrix-health_app-keys:/v/app-keys -v citrix-health_anchors:/v/anchors -v citrix-health_reports:/v/reports -v citrix-health_logs:/v/logs -v "${PWD}/backup:/in:ro" postgres:18-alpine tar xzf /in/citrix-health.tgz -C /v
```

## Not tested yet

The app was built and tested with sample data and stand-ins. These have not been tried for real:

- a real Citrix site, Citrix Cloud account, licence server or Provisioning farm. Some Citrix Cloud field names may differ;
- sign-in over WinRM or Kerberos with a real domain, and a real Windows file server;
- a real mail server and log server (syslog);
- the reports in Microsoft Word, and browsers other than Chromium.

Start with one site and a few packs. Compare the first results with Director before you rely on them.

When names are hidden in a report, a user name on its own in a free message may not be recognised. Read such a report before you send it out.

## For developers

```powershell
docker build -t citrix-health-test .
```

`sh tools/test-all.sh` (on Windows from Git Bash) runs all tests in Docker, in one to two minutes. `npm ci`, then `npm run format:check`, checks the formatting. The design is in [docs/design.md](docs/design.md).

## Licence

[MIT](LICENSE)
