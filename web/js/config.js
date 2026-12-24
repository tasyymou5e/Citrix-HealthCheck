// The words for every setting and limit of a site. The names and defaults come from the server.

const list = (label, help, placeholder) => ({
  type: "list",
  label,
  help,
  placeholder,
});

export const SETTINGS = {
  controllers: list(
    "Delivery Controllers",
    "The servers that run your Citrix site. One server name per line. They are tried in turn until one answers.",
    "ctx-ddc01.hospital.example",
  ),
  storefront_servers: list(
    "StoreFront servers",
    "One server name per line. Leave empty to skip StoreFront.",
  ),
  license_server: {
    type: "text",
    label: "Licence server",
    help: "Leave empty to use the one the Citrix site names.",
  },
  cloud_connectors: list(
    "Cloud Connectors",
    "One server name per line. Leave empty to skip them.",
  ),
  pvs_servers: list(
    "Citrix Provisioning servers",
    "One server name per line. Leave empty if you do not use Provisioning.",
  ),
  profile_shares: {
    type: "shares",
    label: "Profile shares",
    help: "Folders that hold user profiles. “Work it out” looks at each folder, as one share can hold both kinds.",
  },
  domain_controller: {
    type: "text",
    label: "Domain controller",
    help: "One that holds the global catalog. Only needed on the Clean up page, to find profiles of people who left. Leave empty otherwise.",
  },
  monitor_url: {
    type: "text",
    label: "Citrix Director OData address",
    help: "Where Director gets its figures: logon times, session delay and failed connections. It is on the Delivery Controllers, so leave this empty to try the ones you enter in turn. The path /Citrix/Monitor/OData/v4/Data is added for you.",
    placeholder:
      "https://ctx-ddc01.hospital.example/Citrix/Monitor/OData/v4/Data",
  },
  cloud_customer_id: {
    type: "text",
    label: "Citrix Cloud customer ID",
    help: "Shown in the Citrix Cloud console, under Identity and access management, API access. The figures Director shows are then read from Citrix Cloud.",
  },
  cloud_region: {
    type: "choice",
    label: "Citrix Cloud region",
    help: "The region your Citrix Cloud account was made in.",
    options: [
      ["us", "United States"],
      ["eu", "European Union"],
      ["ap-s", "Asia Pacific South"],
      ["jp", "Japan"],
    ],
  },
  cloud_site_id: {
    type: "text",
    label: "Citrix site ID",
    help: "Only needed when your Citrix Cloud account has more than one site.",
  },
  tcp_targets: {
    type: "endpoints",
    label: "Addresses to connect to",
    help: "A TCP connection to each address is timed, to compare the network with what sessions feel. Good choices: NetScaler, StoreFront, Cloud Connectors, Epic servers.",
  },
  ping_targets: list(
    "Addresses to ping",
    "One name or IP address per line. Shows the delay and the share of lost pings. A firewall may block ping. UDP cannot be timed this way, as nothing answers it.",
  ),
  probe_sources: list(
    "Test from these Windows PCs",
    "For example a PC in a clinic, to test the clinic's own line. The PCs are reached over remote management. Leave empty to test from the computer that runs this app.",
  ),
  sampled_hosts: list(
    "Session hosts to sample",
    "Five to ten hosts are enough. Choose them from the nursing units with the slowest sessions.",
  ),
  winrm_transport: {
    type: "choice",
    label: "Remote management",
    help: "How the app reads Windows servers. Remote management (WinRM) must be on there.",
    options: [
      ["http", "HTTP, port 5985 (messages are still encrypted)"],
      ["https", "HTTPS, port 5986"],
    ],
  },
  winrm_auth: {
    type: "choice",
    label: "Sign-in method",
    help: "Keep Negotiate unless your domain allows only one method.",
    options: [
      ["negotiate", "Negotiate"],
      ["kerberos", "Kerberos"],
      ["ntlm", "NTLM"],
    ],
  },
  verify_tls: {
    type: "bool",
    label: "Check server certificates",
    help: "Turn this off only for servers with a self-signed certificate on a network you trust. The app can then no longer tell a real server from a false one.",
  },
  watched_processes: list(
    "Epic processes to measure",
    "Process names without .exe, one per line.",
  ),
  known_domains: list(
    "Known Windows domains",
    "Short domain names, one per line. Needed when Citrix profile folders are named user.DOMAIN: without the domain here, the app cannot tell it from the user name.",
  ),
  exclusions: list(
    "Leave these out",
    "Names of machines, groups or catalogs, one per line. Use * for any text and ? for one character. Results always say how many were left out.",
  ),
  timezone: {
    type: "timezone",
    label: "Time zone",
    help: "Used for shift changes, schedules and trends.",
  },
  shift_windows: list(
    "Shift changes",
    "One per line, as 06:30-07:30. Logons in these times are looked at on their own.",
  ),
  max_machines: {
    type: "number",
    label: "Most machines to check in one run",
    help: "From 1 to 100,000. When a site has more, the result says that some were left out.",
  },
};

/** Which settings are asked first and how the rest is grouped, per kind of site. */
export const LAYOUT = {
  onprem: {
    title: "Where your Citrix servers are",
    first: [
      "controllers",
      "monitor_url",
      "storefront_servers",
      "license_server",
      "pvs_servers",
      "timezone",
    ],
    groups: [
      [
        "User profiles",
        "File shares to look at",
        ["profile_shares", "known_domains", "domain_controller"],
      ],
      [
        "Speed and network tests",
        "Which hosts to measure, what to connect to or ping, and from where",
        [
          "tcp_targets",
          "ping_targets",
          "probe_sources",
          "sampled_hosts",
          "watched_processes",
          "shift_windows",
        ],
      ],
      [
        "How to connect",
        "Remote management and certificates",
        ["winrm_transport", "winrm_auth", "verify_tls"],
      ],
      [
        "What to leave out",
        "Names to skip and the most machines",
        ["exclusions", "max_machines"],
      ],
    ],
  },
  cloud: {
    title: "Where your Citrix servers are",
    first: [
      "cloud_customer_id",
      "cloud_region",
      "cloud_connectors",
      "storefront_servers",
      "license_server",
      "pvs_servers",
      "timezone",
    ],
    groups: [
      [
        "More than one Citrix site",
        "Only for accounts with several sites",
        ["cloud_site_id"],
      ],
      [
        "User profiles",
        "File shares to look at",
        ["profile_shares", "known_domains", "domain_controller"],
      ],
      [
        "Speed and network tests",
        "Which hosts to measure, what to connect to or ping, and from where",
        [
          "tcp_targets",
          "ping_targets",
          "probe_sources",
          "sampled_hosts",
          "watched_processes",
          "shift_windows",
        ],
      ],
      [
        "How to connect",
        "Remote management and certificates",
        ["winrm_transport", "winrm_auth", "verify_tls"],
      ],
      [
        "What to leave out",
        "Names to skip and the most machines",
        ["exclusions", "max_machines"],
      ],
    ],
  },
  demo: {
    first: ["timezone"],
    groups: [["Speed", "Shift changes in the sample", ["shift_windows"]]],
  },
};

/** name: [label, unit]. */
export const LIMITS = {
  rtt_slow_ms: ["Slow session: round trip from", "ms"],
  network_slow_ms: ["Slow network: network round trip from", "ms"],
  network_fast_ms: ["Fast network: network round trip under", "ms"],
  latency_unusable_ms: ["Ignore readings from", "ms"],
  coverage_min_percent: ["Least share of the time that must be read", "%"],
  slow_samples_min: [
    "Fewest slow readings before a cause is named",
    "readings",
  ],
  logon_slow_seconds: ["Slow logon from", "seconds"],
  disk_latency_ms: ["Slow disk from", "ms"],
  profile_size_warning_gb: ["Large profile: warning from", "GB"],
  profile_stale_days: ["Profile not used for", "days"],
  profile_cache_warning_gb: [
    "Large browser or Teams cache: warning from",
    "GB",
  ],
  server_cpu_warning_percent: ["Processor use: warning from", "%"],
  server_cpu_error_percent: ["Processor use: error from", "%"],
  server_logical_processors_minimum: ["Fewest logical processors", ""],
  server_memory_used_warning_percent: ["Memory use: warning from", "%"],
  server_memory_used_error_percent: ["Memory use: error from", "%"],
  server_memory_warning_gb: ["Installed memory: warning under", "GB"],
  server_memory_error_gb: ["Installed memory: error under", "GB"],
  server_disk_free_warning_percent: ["Free disk space: warning under", "%"],
  server_disk_free_error_percent: ["Free disk space: error under", "%"],
  server_uptime_minimum_days: ["Restarted within the last", "days"],
  controller_port_80_required: ["Controllers must answer on port 80", ""],
  controller_port_443_required: ["Controllers must answer on port 443", ""],
  master_image_maximum_age_days: ["Oldest master image", "days"],
  maintenance_error_percent: [
    "Share of machines in maintenance: error from",
    "%",
  ],
  license_las_counts_double: ["Count activation service licences twice", ""],
  license_in_use_warning_percent: ["Licences in use: warning from", "%"],
  license_expiry_warning_days: ["Licence expiry: warning within", "days"],
  license_expiry_error_days: ["Licence expiry: error within", "days"],
  license_support_warning_days: [
    "Customer support end: warning within",
    "days",
  ],
  license_support_error_days: ["Customer support end: error within", "days"],
  license_activation_warning_days: [
    "Activation expiry: warning within",
    "days",
  ],
  license_activation_error_days: ["Activation expiry: error within", "days"],
  vda_uptime_warning_days: ["Days since last start: warning from", "days"],
  vda_uptime_error_days: ["Days since last start: error from", "days"],
  vda_processors_warning_at: ["Logical processors: warning at or under", ""],
  vda_memory_warning_below_gb: ["Installed memory: warning under", "GB"],
  vda_memory_error_below_gb: ["Installed memory: error under", "GB"],
  vda_cpu_warning_percent: ["Processor use: warning from", "%"],
  vda_cpu_error_percent: ["Processor use: error from", "%"],
  vda_memory_used_warning_percent: ["Memory use: warning from", "%"],
  vda_memory_used_error_percent: ["Memory use: error from", "%"],
  vda_disk_free_warning_below_percent: ["Free disk space: warning under", "%"],
  vda_disk_free_error_below_percent: ["Free disk space: error under", "%"],
  vda_data_drives: ["Other drives to check", ""],
  vda_write_cache_drive: ["Drive letter of the write cache", ""],
  vda_write_cache_labels: ["Names a write cache drive can have", ""],
  vda_write_cache_free_warning_below_percent: [
    "Write cache free space: warning under",
    "%",
  ],
  vda_write_cache_free_error_below_percent: [
    "Write cache free space: error under",
    "%",
  ],
  vda_write_cache_error_as_warning: ["Show write cache errors as warnings", ""],
  vda_pvs_write_cache_max_gb: ["Full size of a Provisioning write cache", "GB"],
  vda_mcs_write_cache_max_gb: [
    "Full size of a Machine Creation write cache",
    "GB",
  ],
  vda_write_cache_file_warning_percent: [
    "Write cache file: warning from",
    "% of full size",
  ],
  vda_write_cache_file_error_percent: [
    "Write cache file: error from",
    "% of full size",
  ],
  vda_print_service_warning_only: [
    "Show stopped print services as warnings",
    "",
  ],
  vda_wem_registration_minutes: [
    "Workspace Environment Management must register within",
    "minutes",
  ],
  vda_maintenance_log_days: [
    "Look for maintenance mode changes in the last",
    "days",
  ],
  vda_supported_versions: ["Supported VDA versions", ""],
  vda_last_connection_warning_days: ["Last connection: warning after", "days"],
  vda_last_connection_error_days: ["Last connection: error after", "days"],
  vda_rds_grace_warning_below_days: [
    "RDS grace period left: warning under",
    "days",
  ],
  vda_rds_grace_error_below_days: [
    "RDS grace period left: error under",
    "days",
  ],
  vda_load_index_warning: ["Load index: warning from", "of 10,000"],
  vda_load_index_error: ["Load index: error from", "of 10,000"],
  stuck_logon_minutes: ["Sign-in counts as stuck after", "minutes"],
  stuck_session_hours: ["Session counts as open too long after", "hours"],
  pvs_server_cpu_warning_percent: ["Server processor use: warning from", "%"],
  pvs_server_cpu_error_percent: ["Server processor use: error from", "%"],
  pvs_server_memory_warning_percent: ["Server memory use: warning from", "%"],
  pvs_server_memory_error_percent: ["Server memory use: error from", "%"],
  pvs_server_disk_free_warning_percent: [
    "Server free disk space: warning under",
    "%",
  ],
  pvs_server_disk_free_error_percent: [
    "Server free disk space: error under",
    "%",
  ],
  pvs_server_min_devices: ["Fewest devices a server should serve", "devices"],
  pvs_retries_warning_above: ["Retries: warning above", ""],
  pvs_retries_error_above: ["Retries: error above", ""],
  pvs_target_cache_max_gb: ["Full size of a target's write cache", "GB"],
  pvs_target_cache_warning_percent: [
    "Target write cache: warning from",
    "% of full size",
  ],
  pvs_target_cache_error_percent: [
    "Target write cache: error from",
    "% of full size",
  ],
  pvs_target_cache_drive: ["Drive letter of a target's write cache", ""],
  pvs_default_vdisk: ["Default vDisk", ""],
  pvs_collections: ["Device collections to check", ""],
};

const GROUPS = [
  ["Speed", /^(rtt|network|latency|coverage|slow|logon|disk_latency)/],
  ["User profiles", /^profile_/],
  ["Citrix servers", /^(server_|controller_)/],
  ["Site, catalogs and groups", /^(master_|maintenance_)/],
  ["Licences", /^license_/],
  ["Machines", /^vda_/],
  ["Stuck sessions", /^stuck_/],
  ["Citrix Provisioning", /^pvs_/],
];

export const limitLabel = (name) =>
  LIMITS[name]?.[0] ||
  `${name[0].toUpperCase()}${name.slice(1).replaceAll("_", " ")}`;
export const limitUnit = (name) => LIMITS[name]?.[1] || "";

/** Every limit that a site of this kind can use: {name, fallback, checks}, grouped for the page. */
export function limitGroups(checks, kind) {
  const found = new Map();
  for (const one of checks) {
    if (kind !== "demo" && !one.kinds.includes(kind)) continue;
    for (const [name, fallback] of Object.entries(one.thresholds)) {
      if (!found.has(name)) found.set(name, { name, fallback, checks: [] });
      found.get(name).checks.push(one.title);
    }
  }
  const groups = GROUPS.map(([title, test]) => [
    title,
    [...found.values()].filter((limit) => test.test(limit.name)),
  ]);
  const other = [...found.values()].filter(
    (limit) => !GROUPS.some(([, test]) => test.test(limit.name)),
  );
  if (other.length) groups.push(["Other limits", other]);
  const order = Object.keys(LIMITS);
  const place = (limit) =>
    order.includes(limit.name) ? order.indexOf(limit.name) : order.length;
  return groups
    .filter(([, list]) => list.length)
    .map(([title, list]) => [title, list.sort((a, b) => place(a) - place(b))]);
}
