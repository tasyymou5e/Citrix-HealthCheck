// Guidance: what to do with a finding. Commands are for people to copy: the app never runs them.

import { saveFile } from "../api.js";
import { button, fill, h, say, table } from "../dom.js";
import { link } from "../main.js";

const p = (...text) => h("p", null, ...text);
const list = (...items) =>
  h(
    "ul",
    null,
    items.map((one) => h("li", null, one)),
  );
const steps = (...items) =>
  h(
    "ol",
    null,
    items.map((one) => h("li", null, one)),
  );
const code = (text) => h("code", null, text);
const sub = (title, ...body) =>
  h("section", { class: "stack-s" }, h("h3", null, title), body);

function copyable(title, text, extra) {
  const pre = h(
    "pre",
    { tabindex: "0", "aria-label": title },
    h("code", null, text),
  );
  const copy = button(
    "Copy",
    async () => {
      try {
        await navigator.clipboard.writeText(text);
        say("Copied");
      } catch {
        // No clipboard here: select the text, so Ctrl+C works.
        getSelection().selectAllChildren(pre);
        say("Selected. Press Ctrl+C to copy");
      }
    },
    { class: "btn btn-small", "aria-label": `Copy: ${title}` },
  );
  return h(
    "div",
    { class: "copy" },
    h(
      "div",
      { class: "copy-head" },
      h("span", null, title),
      h("div", { class: "actions" }, copy, extra),
    ),
    pre,
  );
}

const REDIRECTIONS = `<?xml version="1.0" encoding="UTF-8"?>
<!-- Sample. Check every path on a pilot host before you use it. -->
<FrxProfileFolderRedirection ExcludeCommonFolders="0">
  <Excludes>
    <Exclude Copy="0">AppData\\Local\\Microsoft\\Edge\\User Data\\Default\\Cache</Exclude>
    <Exclude Copy="0">AppData\\Local\\Microsoft\\Edge\\User Data\\Default\\Code Cache</Exclude>
    <Exclude Copy="0">AppData\\Local\\Microsoft\\Edge\\User Data\\Default\\Service Worker\\CacheStorage</Exclude>
    <Exclude Copy="0">AppData\\Local\\Google\\Chrome\\User Data\\Default\\Cache</Exclude>
    <Exclude Copy="0">AppData\\Local\\Google\\Chrome\\User Data\\Default\\Code Cache</Exclude>
    <Exclude Copy="0">AppData\\Local\\Google\\Chrome\\User Data\\Default\\GPUCache</Exclude>
    <Exclude Copy="0">AppData\\Local\\Epic\\Hyperdrive\\Cache</Exclude>
    <Exclude Copy="0">AppData\\Local\\Microsoft\\Teams\\Cache</Exclude>
    <Exclude Copy="0">AppData\\Local\\CrashDumps</Exclude>
    <Exclude Copy="0">AppData\\Local\\Temp</Exclude>
  </Excludes>
</FrxProfileFolderRedirection>
`;

const CPM = `!ctx_localappdata!\\Microsoft\\Edge\\User Data\\Default\\Cache
!ctx_localappdata!\\Microsoft\\Edge\\User Data\\Default\\Code Cache
!ctx_localappdata!\\Microsoft\\Edge\\User Data\\Default\\Service Worker\\CacheStorage
!ctx_localappdata!\\Google\\Chrome\\User Data\\Default\\Cache
!ctx_localappdata!\\Google\\Chrome\\User Data\\Default\\Code Cache
!ctx_localappdata!\\Google\\Chrome\\User Data\\Default\\GPUCache
!ctx_localappdata!\\Epic\\Hyperdrive\\Cache
!ctx_localappdata!\\Microsoft\\Teams\\Cache
!ctx_localappdata!\\CrashDumps
!ctx_localappdata!\\Temp`;

const SESSIONS = `Get-BrokerSession -MaxRecordCount 500 |
  Where-Object { $_.SessionState -eq 'Active' } |
  Select-Object UserName, MachineName, ClientName, ClientAddress, ClientVersion, Protocol |
  Sort-Object MachineName |
  Format-Table -AutoSize`;

const ENGINE = `Get-Service frxsvc, ctxProfile -ErrorAction SilentlyContinue | Select-Object Name, Status
Get-ItemProperty 'HKLM:\\SOFTWARE\\FSLogix\\Profiles' -ErrorAction SilentlyContinue | Select-Object Enabled, VHDLocations
Get-ItemProperty 'HKLM:\\SOFTWARE\\FSLogix\\ODFC' -ErrorAction SilentlyContinue | Select-Object Enabled
Get-ItemProperty 'HKLM:\\SOFTWARE\\Policies\\Citrix\\UserProfileManager' -ErrorAction SilentlyContinue | Select-Object ServiceActive`;

const TOOLKIT = "https://github.com/tasyymou5e/FsLogix.Health";

const TOOLKIT_GET = `git clone ${TOOLKIT} "C:\\Program Files\\FSLogixToolkit"`;

const TOOLKIT_START = `Set-Location "C:\\Program Files\\FSLogixToolkit"
pwsh -NoProfile -File .\\Start-FSLogixToolkit.ps1`;

const TOOLKIT_UPDATE = `git -C "C:\\Program Files\\FSLogixToolkit" pull`;

const SECTIONS = [
  ["verdicts", "How to read a finding", verdicts],
  ["triage", "Find the slow part", triage],
  ["insight", "NetScaler HDX Insight by hand", insight],
  ["sessions", "Who is on now, and where", sessions],
  ["caches", "Keep caches out of profiles", caches],
  ["migration", "Move from Citrix profiles to FSLogix", migration],
  ["fslogix", "Check FSLogix on a host", fslogix],
  ["access", "What the app needs to read", access],
];

export function render(ctx) {
  const chosen = SECTIONS.find(([id]) => id === ctx.part) || SECTIONS[0];
  if (ctx.part) ctx.title(chosen[1]);
  fill(
    ctx.root,
    h(
      "div",
      { class: "guide" },
      h(
        "nav",
        { "aria-label": "Guidance topics" },
        h(
          "ul",
          { class: "guide-list" },
          SECTIONS.map(([id, title]) =>
            h(
              "li",
              null,
              h(
                "a",
                {
                  href: link("guidance", id),
                  "aria-current": id === chosen[0] ? "page" : null,
                },
                title,
              ),
            ),
          ),
        ),
      ),
      h(
        "article",
        { class: "prose stack-l" },
        ctx.part ? null : h("h2", null, chosen[1]),
        chosen[2](),
      ),
    ),
  );
}

function verdicts() {
  return [
    p(
      "Citrix measures two times for each session. The app compares them to say where the time goes.",
    ),
    list(
      [
        h("b", null, "Session round trip"),
        " (IcaRttMS) is the time from a key press to the change on screen. It includes the work on the host.",
      ],
      [
        h("b", null, "Network round trip"),
        " is the time on the wire only. Citrix reports it one way (IcaLatencyMS), so the app doubles it.",
      ],
    ),
    p(
      "A reading is slow when the session round trip is 150 ms or more. With the default limits, a slow reading is then put down to one of these:",
    ),
    table(
      "Causes of a slow reading",
      [
        { key: "name", label: "Finding" },
        { key: "rule", label: "Network round trip" },
        { key: "next", label: "Where to look" },
      ],
      [
        {
          name: "Network",
          rule: "80 ms or more",
          next: "Wi-Fi, WAN, VPN and the client's own connection",
        },
        {
          name: "Host",
          rule: "Under 30 ms",
          next: "Processor, disk and graphics of the machine the session runs on",
        },
        {
          name: "Both",
          rule: "Between 30 and 80 ms",
          next: "Start with the worst places: one client network or one machine",
        },
        {
          name: "Not known",
          rule: "Not read, or not believable",
          next: "Nothing can be said. Look at what was not read",
        },
      ],
    ),
    sub(
      "Logons",
      p(
        "The slowest phase tells who can help. A slow profile load points to large profiles, a slow file share, or a virus scanner that scans the profile disks (.vhdx). Slow policies or scripts with a quick profile load point to Group Policy and logon scripts, not to profiles.",
      ),
    ),
    sub(
      "Hosts",
      p(
        "A disk that takes more than 15 ms to answer is slow. Compare it with the time of day: a rise only at shift changes is a logon storm. A rise all day is a steady shortage.",
      ),
    ),
    sub(
      "Not known is not good",
      p(
        "Too few readings, a gap in collection or an account without the rights gives Not known. The app says so and does not guess. Hatched parts of a chart were not read.",
      ),
      p(
        "Slowest 5% from 200 ms means that 1 in 20 readings was slower than 200 ms. Averages hide those people, so the app does not judge by them.",
      ),
    ),
    sub(
      "A good first week",
      steps(
        "Turn on collection every 5 minutes and leave it on for 7 days.",
        "Enter 5 to 10 sampled hosts, from the unit that complains most.",
        "Look at the shift changes, 06:30 to 07:30 and 18:30 to 19:30, apart from the rest of the day.",
      ),
    ),
  ];
}

function triage() {
  return [
    p(
      "Start with what people feel, then compare the two times. Each row says what to test before you hand it to another team.",
    ),
    table(
      "Where the time goes",
      [
        { key: "seen", label: "What you see" },
        { key: "where", label: "Likely place" },
        { key: "causes", label: "Usual causes" },
        { key: "test", label: "How to be sure" },
      ],
      [
        {
          seen: "Slow round trip, slow network",
          where: "Client network, WAN or VPN",
          causes:
            "Packet loss, weak Wi-Fi, packet size (MTU), VPN traffic taking a detour",
          test: "Group by client network. Run ping or MTR from the ward. Check whether sessions fell back from EDT (UDP) to TCP",
        },
        {
          seen: "Slow round trip, quick network",
          where: "The host",
          causes:
            "Busy processor, waiting for a physical processor (CPU Ready), disk queue, graphics",
          test: "Group by machine. Compare with the host charts or PerfMon",
        },
        {
          seen: "HDX Insight: slow WAN side, quick datacentre side",
          where: "Outside client, the last stretch",
          causes:
            "Home internet, a remote gateway, the client's own processor or virus scanner",
          test: "Compare a wired and a wireless client at the same place",
        },
        {
          seen: "HDX Insight: quick WAN side, slow datacentre side",
          where: "Inside your datacentre",
          causes:
            "Full link between gateway and hosts, busy NetScaler, slow storage",
          test: "Check interface drops on the NetScaler and the network hops to the hosts",
        },
        {
          seen: "Only logons are slow",
          where: "Profile, policies or scripts",
          causes:
            "Large profile, slow file share, scripts that wait for something",
          test: [
            "Look at the slowest logon phase. On a host, read the event log ",
            code("FSLogix Apps/Operational"),
          ],
        },
      ],
    ),
    p(
      "One client network in common points to the network. One host in common points to processor or storage. ",
      h("a", { href: link("guidance", "sessions") }, "See who is on now"),
    ),
  ];
}

function insight() {
  return [
    p(
      "The app does not read NetScaler. If your sessions go through a NetScaler Gateway and you have NetScaler Console (ADM), HDX Insight splits the round trip in two. That tells an outside problem from an inside one.",
    ),
    steps(
      "In NetScaler Console, open HDX Insight and choose the time when people complained.",
      "Find the user or the client address, and open the session.",
      "Write down the two times: WAN latency (client to NetScaler) and DC latency (NetScaler to host).",
      "Do the same for someone who has no problem, at the same hour.",
      "Compare them with the table below.",
    ),
    table(
      "The two halves of the round trip",
      [
        { key: "wan", label: "WAN latency" },
        { key: "dc", label: "DC latency" },
        { key: "means", label: "What it means" },
      ],
      [
        {
          wan: "High",
          dc: "Low",
          means:
            "The client side: home internet, Wi-Fi, a remote site or the client itself",
        },
        {
          wan: "Low",
          dc: "High",
          means:
            "Your datacentre: the link to the hosts, the NetScaler or the hosts",
        },
        {
          wan: "High",
          dc: "High",
          means:
            "Check the NetScaler first, because both halves pass through it",
        },
        { wan: "Low", dc: "Low", means: "Not the network. Look at the host" },
      ],
    ),
    p(
      "Menu names can differ between versions. If HDX Insight is empty, it is not turned on for that gateway, and nothing is known from it.",
    ),
  ];
}

function sessions() {
  return [
    p(
      "When people complain now, look at who is on, from where and on which host. Run this on a Delivery Controller, as someone who may read the Citrix site. It changes nothing.",
    ),
    copyable("Active sessions, by host (PowerShell)", SESSIONS),
    list(
      "The slow people share the start of a client address: look at that network.",
      "They share a machine name: look at the processor and storage of that host.",
      "They share neither: look at what they do have in common, such as the application or the client version.",
    ),
    p(
      "It lists at most 500 sessions, and shows names of people. Do not paste the result into a ticket that others can read.",
    ),
  ];
}

function caches() {
  const save = button(
    "Download redirections.xml",
    () =>
      saveFile(
        new Blob([REDIRECTIONS], { type: "application/xml" }),
        "redirections.xml",
      ),
    { class: "btn btn-small" },
  );
  return [
    p(
      "Most oversized profiles are full of browser and Teams caches. They can be made again, so they need not travel with the user.",
    ),
    sub(
      "For FSLogix",
      steps(
        "Save this file on a share that the hosts can read.",
        [
          "Set ",
          code("RedirXMLSourceFolder"),
          " to that folder on a few pilot hosts.",
        ],
        "Check every path on a pilot host. The Epic path in particular differs between versions.",
        "After a full shift and a logoff, look at the profile sizes again.",
      ),
      copyable("redirections.xml", REDIRECTIONS, save),
      p(
        "What is left out is written on the host's own disk while the user is on, so check that it has room.",
      ),
    ),
    sub(
      "For Citrix Profile Management",
      p("Enter these lines in the policy for excluded folders."),
      copyable("Excluded folders", CPM),
    ),
    sub(
      "New Teams",
      p(
        "New Teams keeps its cache in another place: ",
        code("%LocalAppData%\\Packages\\MSTeams_8wekyb3d8bbwe\\LocalCache"),
        ". Read Microsoft's advice for your version before you leave it out, because parts of it hold settings.",
      ),
    ),
    sub(
      "Never leave out",
      list(
        "Bookmarks and Preferences of Edge and Chrome",
        "Login Data, and Cookies if people should stay signed in",
        "The user's own Epic settings",
      ),
    ),
    sub(
      "Make a profile disk smaller",
      p(
        "Leaving out caches stops growth. It does not shrink a disk file that is already large. Do this for one file at a time, only while the user is signed out, and after a backup. It needs the Hyper-V module.",
      ),
      copyable(
        "Shrink one profile disk (PowerShell). This changes the file",
        "Optimize-VHD -Path '<path to the file.vhdx>' -Mode Full",
      ),
    ),
    p(
      "Never delete a profile because of its age alone. Someone on long leave comes back.",
    ),
  ];
}

function migration() {
  return [
    p(
      "Do this in four steps, with one group of hosts at a time. At no point may two products own the same profile.",
    ),
    sub(
      "Before you start: which product is in use?",
      p(
        "One share can hold profiles of both kinds, and one host can run both. On a host, run this. Checks only read. Only the Clean up page can change something, after you confirm it.",
      ),
      copyable("Which profile product runs here (PowerShell)", ENGINE),
      list(
        [
          "FSLogix: ",
          code("frxsvc"),
          " is running and Profiles has ",
          code("Enabled"),
          " 1.",
        ],
        [
          "Citrix Profile Management: ",
          code("ctxProfile"),
          " is running and ",
          code("ServiceActive"),
          " is 1.",
        ],
        [
          "Both by design: ODFC has ",
          code("Enabled"),
          " 1 and Profiles does not. FSLogix then holds only Office data.",
        ],
      ),
    ),
    sub(
      "Step 1: prepare the share",
      list(
        "Allow about 15 to 30 GB for each user when Outlook and Teams data is included.",
        "Use fast storage that supports SMB 3.1.1 with encryption.",
        "Let users create a folder at the top level only, and give full rights below it to the creator (CREATOR OWNER).",
        "Sign in as a test user and check that no other person's folder opens.",
      ),
    ),
    sub(
      "Step 2: a pilot group",
      list(
        "Install the FSLogix agent on a few hosts.",
        [
          "Set ",
          code("Enabled"),
          " to 1, ",
          code("VHDLocations"),
          " to the share, ",
          code("VolumeType"),
          " to VHDX, ",
          code("SizeInMBs"),
          " to the size you chose and ",
          code("FlipFlopProfileDirectoryName"),
          " to 1.",
        ],
        [
          "Set ",
          code("RedirXMLSourceFolder"),
          " to keep caches out. ",
          h("a", { href: link("guidance", "caches") }, "See the sample file"),
        ],
        [
          "Sign in and check that ",
          code("\\\\share\\username_SID\\Profile_username.VHDX"),
          " appears.",
        ],
      ),
    ),
    sub(
      "Step 3: move the users",
      p(
        "Start with a clean profile and bring over only what people miss. That carries the least risk for Epic Hyperdrive.",
      ),
      list(
        "Move Desktop, Documents, Favorites and the Epic personal settings.",
        "Or convert old profiles while the users are signed out. Test that on copies first, because it also brings old faults along.",
        "Check bookmarks, printers and Epic personal settings with a few people before you go on.",
      ),
    ),
    sub(
      "Step 4: one owner",
      list(
        [
          "Set ",
          code("ServiceActive"),
          " to 0 for Citrix Profile Management on the hosts that moved, unless you use FSLogix for Office data only.",
        ],
        "Look in Event Viewer that Citrix Profile Management no longer writes profiles back.",
        "Keep the old share, read-only, until everyone has worked a full cycle of shifts.",
      ),
    ),
  ];
}

function fslogix() {
  const out = (href, text) =>
    h("a", { href, target: "_blank", rel: "noopener noreferrer" }, text);
  return [
    p(
      "FsLogix.Health is a separate PowerShell tool that checks FSLogix on a Windows computer: its settings, services, containers and known problems. This app does not download or run it, and its results do not appear here.",
    ),
    p(out(TOOLKIT, "Open FsLogix.Health on GitHub (new tab)")),
    sub(
      "What it needs",
      list(
        "Windows 11 24H2 or Windows Server 2025, or later",
        "PowerShell 7.4 or later",
        "Git, or the ZIP file below",
      ),
    ),
    sub(
      "Get it and start it",
      steps(
        [
          "On the computer to check, open PowerShell 7 as administrator and download the tool. The folder must be one that only administrators can change.",
          copyable("Download FsLogix.Health (PowerShell)", TOOLKIT_GET),
        ],
        [
          "Open PowerShell 7 as a normal user and start it. Checks that need an administrator are skipped.",
          copyable("Start FsLogix.Health (PowerShell)", TOOLKIT_START),
        ],
      ),
      p(
        "No Git there? ",
        out(`${TOOLKIT}/archive/HEAD.zip`, "Download the ZIP file"),
        ", unpack it into the same folder, and run ",
        code("Get-ChildItem -Recurse | Unblock-File"),
        " in it as administrator.",
      ),
      p(
        "It checks Office containers only, until you change the container mode in its window.",
      ),
    ),
    sub(
      "Get a newer version",
      copyable("Update FsLogix.Health (PowerShell)", TOOLKIT_UPDATE),
    ),
    p(
      "The tool can also repair settings. Repairs change the computer, and they are not in the audit trail of this app. Preview them first.",
    ),
  ];
}

function access() {
  return [
    p(
      "The app runs in Docker on one computer and reads your servers from there. Checks only read. Only the Clean up page can change something, after you confirm it.",
    ),
    list(
      [
        "Windows servers: ",
        h("b", null, "WinRM"),
        " must be on. It uses port 5986 (HTTPS) or 5985 (HTTP). The account usually has to be a local administrator to read services, events and counters.",
      ],
      [
        "Citrix site: the account needs a Citrix administrator role that can read. ",
        h("b", null, "Read Only Administrator"),
        " is enough for the checks of the site.",
      ],
      [
        h("b", null, "Profile shares"),
        ": port 445. The account must be able to list the folders. It needs no right to open the files.",
      ],
      [
        h("b", null, "Citrix Cloud"),
        ": an API client (client ID and secret) and the customer ID, made in the Citrix Cloud console. A Windows password does not sign in to Citrix Cloud.",
      ],
      [
        "Names: the computer with Docker must be able to find and reach the servers. If names are not found, set ",
        code("APP_DNS"),
        " to your DNS server in the ",
        code(".env"),
        " file and start the app again.",
      ],
    ),
    sub(
      "How the app protects an account",
      list(
        "A password is tried on one server first. If it is refused, the run stops.",
        "Two refusals within 60 minutes stop the account from being used, so your domain does not lock it. You can change that under Settings.",
        "The account under Working as stays in one browser tab. It is forgotten when you reload or close the page, after 60 minutes without use, or when a server refuses it.",
        "A saved account works only for the servers it was saved for. When those change, enter the password again.",
      ),
    ),
    p(
      "Use Test servers on the page of a site to see which server does not answer, and why. ",
      h("a", { href: link("sites") }, "Go to sites"),
    ),
  ];
}
