# Security Policy

**English** · [Русский](SECURITY.ru.md)

## Reporting a vulnerability

Please do not disclose vulnerability details in public issues before a fix is
available. Use the repository's **GitHub Security Advisories** ("Report a
vulnerability"): only the maintainers can see the report.

Include the version (`APP_VERSION`, shown in the About window), the steps to
reproduce, and the affected component (GUI / helper / MCP).

## Security model

### Privileges (pkexec)

The GUI runs as a regular user. Every write operation goes through
`pkexec diskmanager-helper`, a separate root process with its own polkit policy
(administrator password required; the action file is
`packaging/org.diskmanager.smartctl.policy`, installed to
`/usr/share/polkit-1/actions/`). The helper accepts only a fixed set of actions
defined as argparse subcommands: it cannot be used to run an arbitrary command.
Every call is written to the audit log.

The helper is a single large file (`scripts/diskmanager-helper.py`). For easier
review it starts with an **audit map**: a table of contents with the line number
of every section — recovery, fsck, surface scan, sector remap, badblocks,
hardware resets, package install, the MCP permit broker, and finally the
argparse allowlist which is the only entry point.

The full threat model review is in `docs/SECURITY_AUDIT_2026-12.md` (in Russian).

### Operating modes (Auto / Manual)

The default is **Auto**: read-only monitoring and diagnostics. Destructive
operations are available in **Manual** mode, and each one requires its own
confirmation (for example, typing a word for badblocks). There is also a
safeguard at the helper level: destructive actions (`badblocks-*`,
`sector-remap`, hardware resets, writing `fsck`, `recovery-*`) are rejected with
`op_mode_blocked` while Auto is active, and the pkexec process is not started
at all.

### AI access (MCP)

An external AI client can **ask** for permission to run disk operations. The
permission model:

- A **permit** is granted by a human, through a confirmation window and a
  password (pkexec + `mcp-grant`). The AI cannot obtain access on its own.
- A permit is limited to a device (bound to its serial number), a list of
  operations (`ops`), a maximum risk level (`max_risk` R1–R3) and a lifetime
  (`minutes`). Destructive operations require a separate confirmation that a
  backup exists.
- **Formatting, wiping and cloning disks are never available to the AI**:
  permits do not cover them.
- Permits live in sockets under `/run/diskmanager-mcp` (tmpfs). They expire,
  disappear on reboot, and can be revoked manually from the tray menu (the item
  shows how many are active) or from the CLI.
- **stdio** is the only transport that offers action tools. The optional **TCP**
  transport (`config.ini [mcp] transport=tcp`) does not authenticate the client:
  action tools are rejected with `transport_untrusted`, and only read-only
  `get_*` tools are available.
- The local LLM layer (Ollama) accepts only a loopback endpoint and sends an
  allowlist of facts (model, type, temperature, signals), without serial
  numbers, paths or mount points.

### What has been checked

Last recorded check: 27 December 2026, before the 1.1.0 release.
The results below describe that check. They do not establish that changes in
1.2.0 or later have received the same review. A new review should record its
date, version or commit, tools and remaining findings.

- The application code was scanned with Snyk Code and Semgrep, and the source
  tree with gitleaks (leaked secrets). No open high-severity issues are known to
  us; remaining warnings were reviewed by hand.
- The privileged helper was reviewed separately, see the audit linked above.
- **There has been no independent third-party audit.** These checks lower the
  risk but do not prove that the program has no vulnerabilities.

### Limits of responsibility

DiskManager performs operations that can change data irreversibly. Always make a
backup before writing. The recovery tools (recovery/badblocks/remap) are meant
for experienced users and report honestly: a helper error is never presented as
success.
