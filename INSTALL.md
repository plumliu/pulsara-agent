# Install Pulsara

[简体中文](INSTALL.zh-CN.md) · [Build from source](DEVELOPMENT.md)

## Download

Choose the DMG for macOS 15 or later on Apple Silicon from [published releases](https://github.com/plumliu/pulsara-agent/releases). Check the version on the release page. To build the current source (0.3.0), Windows with WSL or Ubuntu, see the [development guide](DEVELOPMENT.md).

## macOS

1. Open the DMG and drag Pulsara into Applications.
2. Eject the DMG, then open Pulsara from Applications.
3. If macOS blocks it, use System Settings → Privacy & Security → Open Anyway after checking the download source. This preview has an ad-hoc signature covering the app and bundled resources; it has no Developer ID distribution signature or Apple notarization. A valid ad-hoc signature does not establish Gatekeeper trust. [Apple instructions](https://support.apple.com/en-us/102445)

If macOS reports that the application is damaged, download the current DMG again. Include the output of `codesign --verify --deep --strict --verbose=2 /Applications/Pulsara.app` in an issue if verification still fails.

macOS separately controls access to Desktop, Documents and other protected folders. Choose the folders you need in System Settings → Privacy & Security → Files & Folders. [Apple file-access guidance](https://support.apple.com/guide/mac-help/mchld5a35146/mac). After re-signing, an existing Full Disk Access grant may no longer match the app. If system logs report a code-requirement mismatch, remove the old entry and add the current Pulsara app to renew that grant. Full Disk Access covers the entire disk; choose the scope you need.

### Desktop control on macOS

Choosing Full Access (完全访问) in the main session lets the agent edit files and operate your desktop through Code Mode for that turn. You can skip the first-run guide. Open Settings → General → System Permissions (设置 → 通用 → 系统权限) at any time to check and request Accessibility for controls and input, or Screen Recording for window screenshots. Screen text, screenshots and input may enter local history and model context.

Enable Pulsara in macOS System Settings → Privacy & Security. If missing, use the plus button to select Pulsara from Applications. Returning to Pulsara refreshes its status. If macOS requires a restart, save your work, quit Pulsara completely and reopen it. Folder access is managed separately.

Open 桌面控制 (Desktop Control) or the menu bar icon during use to see who has control and why the agent paused. Choose 我来接管 (Take Over) to stop desktop actions and capture immediately. Pulsara releases any keys and mouse buttons it holds. If the menu reports an uncertain release, check the keyboard and mouse first. When ready, send a message in the main session. The agent regains control automatically on the new turn and must select the window again.

## Windows + WSL2

The following setup applies to a Windows package built from source.

1. If needed, [install WSL2 and Ubuntu](https://learn.microsoft.com/windows/wsl/install). Restart when prompted, open Ubuntu once, and finish creating your Linux user.
2. Run the EXE installer, then open Pulsara from the Start menu. The installer is unsigned; Windows may show an unknown-publisher warning.
3. On first launch, select your WSL2 Ubuntu and connect. Pulsara uses its default non-root user and installs the bundled Linux application resources, preserving interop, automount and other work in the distribution.

Choose project folders under your Linux user's home directory. The Browse button also opens the Windows folder picker at that WSL home; Windows drive paths and folders outside the selected Linux home cannot be used as project directories. Windows attachments can be selected or dropped into the composer.

## Model setup

Add a model connection in Settings, then start a quick session or open a project folder. Python, PostgreSQL, Chromium and search tools are bundled; you do not need uv, Docker or a separate database.

MCP tool search uses BM25 out of the box. When Settings → Memory retrieval → Semantic search has a complete Embedding connection, Pulsara sends search terms and the visible tools' public names and descriptions to that endpoint for semantic search. It stores tool vectors in its local database. Input suggestions and history search for recall default to off. Enable input suggestions in Settings → General and history search in Settings → Memory retrieval.

## Data and updates

| Data | Location |
| --- | --- |
| Settings, sessions and database | `~/.pulsara`, or the configured `PULSARA_HOME` |
| Quick-start folders | `<Pulsara home>/workspaces/quick-*` |
| Windows app's Linux resources | `~/.local/share/pulsara/runtime/<version>` in the selected WSL user account |

On Windows, these data paths belong to the Linux user. The Windows app-data directory holds host settings and logs; setting `PULSARA_HOME` in Windows does not select the Linux data home.

Fully quit Pulsara before updating; closing its window leaves it running in the background. On macOS, replace the app in Applications. On Windows, run the new installer. The installer refuses to continue if tasks or database maintenance have not settled.

**Pulsara does not automatically migrate incompatible databases.** If you need to retain your data, quit the app and leave the reset unconfirmed.

The Windows uninstaller offers two choices. Both remove the app and its WSL runtime resources:

- **Keep personal data** (default): retain settings, sessions and files.
- **Uninstall completely**: also delete settings, sessions, the database and quick-start files.

Ubuntu and project folders outside the Pulsara data directory are preserved. Explicit uninstall requests a normal Pulsara shutdown, then terminates verified application processes if they do not respond and stops its dedicated database before cleanup. This can interrupt unfinished work; it never terminates the WSL distribution. If process exit cannot be confirmed or cleanup fails, uninstall reports the error and stops for retry.

**Incompatible local data after upgrading:** The startup page explains the incompatibility. Select the permanent-deletion checkbox above the buttons, then click “Reset and start over”. Pulsara stops its dedicated database, clears the current personal data and initializes the current database before reopening the workbench. No old data is migrated. This removes model connections, API keys, authorizations, sessions, memory, skill/plugin configuration, attachments and quick-start files inside the data home. Configure your models again afterwards. Project files outside that home remain untouched; save any files you need before confirming. Ordinary network, permission or database-occupancy errors do not offer this reset action.

Development and installed builds share the default data home. Quit one before opening the other. Updates are manual.

## Command line

On macOS, Pulsara registers `~/.local/bin/pulsara` on first launch. Native Ubuntu deb packages manage `/usr/bin/pulsara`. Check the entry in Settings → Local services → Command line; existing commands are not overwritten and PATH is not modified automatically.

For Windows, use the command path shown in Settings inside a WSL terminal. Launch the desktop app from Windows.

```sh
pulsara --version
pulsara --help
```

Report issues with your OS, version and reproduction steps in [GitHub Issues](https://github.com/plumliu/pulsara-agent/issues). Do not include API keys or OAuth tokens.
