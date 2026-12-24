// FSLogix: the link to a separate tool, and the commands to get it. The app never downloads or runs it.

import { fill, h } from "../dom.js";
import { code, copyable, list, p, steps, sub } from "./guidance.js";

const TOOLKIT = "https://github.com/tasyymou5e/FsLogix.Health";

const TOOLKIT_GET = `git clone ${TOOLKIT} "C:\\Program Files\\FSLogixToolkit"`;

const TOOLKIT_START = `Set-Location "C:\\Program Files\\FSLogixToolkit"
pwsh -NoProfile -File .\\Start-FSLogixToolkit.ps1`;

const TOOLKIT_UPDATE = `git -C "C:\\Program Files\\FSLogixToolkit" pull`;

export function render(ctx) {
  const out = (href, text, cls) =>
    h(
      "a",
      { href, target: "_blank", rel: "noopener noreferrer", class: cls },
      text,
    );
  fill(
    ctx.root,
    h("article", { class: "prose stack-l" }, [
      p(
        "FsLogix.Health is a separate PowerShell tool that checks FSLogix on a Windows computer: its settings, services, containers and known problems. This app does not download or run it, and its results do not appear here.",
      ),
      h(
        "div",
        { class: "actions" },
        out(TOOLKIT, "Open on GitHub (new tab)", "btn btn-main"),
        out(`${TOOLKIT}/archive/HEAD.zip`, "Download as ZIP", "btn"),
      ),
      sub(
        "What it needs",
        list(
          "Windows 11 24H2 or Windows Server 2025, or later",
          "PowerShell 7.4 or later",
          "Git, or the ZIP file",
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
          "No Git there? Choose Download as ZIP and unpack it, so that ",
          code("Start-FSLogixToolkit.ps1"),
          " is directly in the same folder. Then run ",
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
    ]),
  );
}
