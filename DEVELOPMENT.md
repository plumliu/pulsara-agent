# Build Pulsara

[简体中文](DEVELOPMENT.zh-CN.md) · [Installation](INSTALL.md) · [Downloads](https://github.com/plumliu/pulsara-agent/releases)

Read [AGENTS.md](AGENTS.md) before changing code. Build native resources on the target OS; Windows uses a Linux payload built in WSL2 Ubuntu and an Electron shell built on Windows.

MCP first-request preparation and real-model acceptance follow the [MCP nonblocking startup contract](archived_docs/PULSARA_MCP_NONBLOCKING_STARTUP_IMPLEMENTATION_SPEC.zh.md). MCP networking and optional resource-template discovery follow the [MCP host-network contract](archived_docs/PULSARA_MCP_HOST_NETWORK_AND_OPTIONAL_TEMPLATES_IMPLEMENTATION_SPEC.zh.md).

## Build tools

`mise.toml` pins Node.js 22.23.3, uv 0.13.4 and protoc 34.0. `.python-version` pins Python 3.12.15; uv manages the repository `.venv`.

- Native builds: a C compiler, make, pkg-config, Bison and Flex.
- macOS 15+ Apple Silicon: Xcode command-line tools and `brew bundle --file desktop/Brewfile`.
- Ubuntu: binutils, patchelf, xz-utils and libopenblas0, plus the packages below. Ubuntu release numbers are not enforced; actual native dependency compatibility still matters.
- Windows: the system .NET Framework compiler, used to build the interop helper.

Resources include PostgreSQL 17.9, pgvector 0.8.1, pg_search 0.26.1, Python and Playwright Chromium. The pg_search packages target macOS ARM64 Sequoia and Ubuntu Noble PG17 x86_64/ARM64.

Local media decoding uses the locked PyAV wheel and its FFmpeg libraries. Pillow composes the output frames and pysubs2 decodes ASS formatting. The optional cloud client uses the OpenAI transcription protocol. Run `.venv/bin/python -m tests.dogfood.run_media_understanding_dogfood --model <saved-vision-model> --output output/media-acceptance/provider.json` on a managed desktop database to check the real Host and model connection in an isolated database and temporary home. See the [media implementation and acceptance record](archived_docs/PULSARA_VIDEO_UNDERSTANDING_IMPLEMENTATION_SPEC.zh.md).

## macOS

From the repository root:

```sh
brew bundle --file desktop/Brewfile
mise trust
mise install
mise run --jobs 1 desktop:package
```

The DMG is written to `desktop/release`. For an unpacked app, run `mise run --jobs 1 desktop:verify`, then `mise exec -- npm --prefix desktop run package:dir`. electron-builder owns recursive ad-hoc signing (`mac.identity: "-"`) and strict bundle verification; do not set the identity to `null`, which skips signing and can leave Electron's linker signature without a resource seal. The preview retains its existing non-hardened runtime behavior. Developer ID signing and notarization require separate configuration.

For local Computer Use development, run `npm --prefix desktop run prepare:computer` after installing the desktop dependencies. `npm --prefix desktop start` includes this step. The script builds the Swift helper and verifies the project-local Electron app. On a fresh install it ad-hoc signs the linker-only app under `desktop/node_modules`. It leaves valid signatures and the cached Electron ZIP unchanged. Run `desktop/native/computer-use/build.sh test` for isolated Swift tests. See the [macOS fixture guide](computer_use/rig/README.zh.md) for desktop integration tests.

Before uploading a DMG, run `hdiutil verify`, mount it read-only, copy the app out with `ditto`, and run `codesign --verify --deep --strict --verbose=2` on the copied app. Also verify `Contents/_CodeSignature/CodeResources` exists. Do not modify the app after signing. Gatekeeper trust is a separate check; ad-hoc signing does not provide Developer ID identity or notarization.

For an isolated first-launch check, use a private data home with its real, canonical path and keep it short enough for the Unix socket. macOS `/var` and `/tmp` aliases resolve to `/private/var` and `/private/tmp`; the backend rejects aliased runtime paths. Run the bundled Python/CLI entry for `--version`; `--pulsara-cli` is the Linux executable wrapper's flag, not a macOS GUI option.

## Windows + WSL2

Use two checkouts of the same commit. Keep the Linux checkout on WSL's ext4 filesystem and the Windows checkout on Windows. Each has its own `.venv` and `node_modules`.

In WSL2 Ubuntu, after installing the native build dependencies:

```sh
mise trust
mise install
mise run --jobs 1 desktop:verify
mise run --jobs 1 desktop:wsl-payload
```

Copy `desktop/build/wsl-payload/payload.tar` and `manifest.json` into `desktop/resources/wsl-payload/` in the Windows checkout. Then run in PowerShell:

```powershell
mise trust
mise install
mise run --jobs 1 desktop:windows-package
```

The EXE is written to `desktop/release/Pulsara-<version>-windows-x64.exe`. The build verifies the payload version and checksum and compiles the Windows helper. See [INSTALL.md](INSTALL.md) for setup and data locations.

## Native Ubuntu

Native Ubuntu x64/arm64 desktop acceptance remains deferred. To build locally, install mise and run as a normal user:

```sh
sudo apt update
sudo apt install -y build-essential bison flex pkg-config binutils patchelf \
  libopenblas0 xz-utils ca-certificates curl git libyaml-0-2 libcrypt1
mise trust
mise install
mise run desktop:bootstrap
mise exec -- .venv/bin/python -m playwright install-deps chromium
mise run --jobs 1 desktop:package
sudo apt install ./desktop/release/Pulsara-0.3.0-linux-amd64.deb
```

Use the arm64 filename on ARM64. A container build uses the same task graph:

```sh
docker buildx build --platform linux/arm64 --target installer \
  --output type=local,dest=desktop/release/linux-arm64 \
  -f desktop/build-environment.Dockerfile .
```

For amd64, use `linux/amd64` and a separate output directory. Docker is a build option, not a runtime requirement.

## Incremental builds and checks

On macOS quit the installed app and run `mise run desktop:dev` for daily development. It rebuilds resources and reuses the project-local signed Electron host. Frontend, Python and Swift edits leave that host signature intact. Its grants are separate from the installed app. Recheck after reinstalling dependencies or updating Electron. Only grant permissions in a trusted development environment because the host loads project code.

For repeated installation tests with a stable signing identity, select the same certificate from `security find-identity -v -p codesigning` each time. With resources ready and `SIGNING_IDENTITY` set to that identity, run `npm --prefix desktop run package:dir -- --mac --arm64 --publish never --config.mac.identity="$SIGNING_IDENTITY" --config.forceCodeSigning=true`. Compare designated requirements using `codesign -d -r-` on both app bundles. Default ad-hoc preview builds may need fresh grants after a rebuild. See [Apple TN3127](https://developer.apple.com/documentation/technotes/tn3127-inside-code-signing-requirements).

If the signature changed and Pulsara still reports missing capture access after a restart despite an enabled macOS switch, open Privacy & Security → Screen & System Audio Recording. Remove the stale Pulsara entry, use the plus button to add the current `/Applications/Pulsara.app`, then reopen as prompted and check Settings → General → System permissions in Pulsara. Toggling the switch alone can preserve the old signing requirement.

Verify capture with a real test window. Even after a successful preflight, macOS may display a reminder about bypassing the system window picker during direct capture. Pulsara requests a still image by window ID without recording audio. macOS manages the reminder.

After `npm --prefix frontend ci`, run `.venv/bin/python tools/generate_code_mode_sdk.py` to rebuild the [Code Mode API](src/pulsara_agent/bundled_skills/pulsara-code-mode/references/tool-calling/api/index.md) and [Computer Use declarations](src/pulsara_agent/bundled_skills/pulsara-computer-use/SKILL.md). Edit desktop guidance, links and examples in the Computer Use skill and its topic pages. The generator refreshes their TypeScript blocks from [computer.d.ts](computer_use/computer.d.ts) and checks method coverage against the runtime schema. Run `.venv/bin/python -m pytest -q tests/test_computer_use_docs.py` to type-check the Cell examples and verify provider prefix continuity across permission changes offline. Desktop installation, native input and real-model checks are separate [acceptance tasks](PULSARA_COMPUTER_USE_IMPLEMENTATION_SPEC.zh.md#12-覆盖与验收).

`src/pulsara_agent/desktop_app/static/` is generated by Vite and is not tracked by Git or included in source archives. The `desktop:application` task depends on `desktop:renderer`, so desktop packages build it before creating the application wheel. Hatch explicitly includes the generated directory in the wheel; it reports a missing renderer instead of silently producing a package without the UI. Editable installs can precede renderer generation. For a standalone wheel, prepare the native dependencies as usual, run `npm --prefix frontend ci` and `npm --prefix frontend run build:desktop`, then build the wheel with uv.

`desktop:application` builds the application wheel in a temporary directory and passes `--no-cache` to both `uv build` and `uv pip install`. Editable installs use the prepared native tools in the checkout. Dependency downloads and mise tasks retain their caches. Standard `desktop:verify` and `desktop:package` tasks include resource smoke checks.

For repeated builds, reuse prepared resources while their inputs match. After a local reinstall, verify the installed app and remove the previous bundle and disposable build outputs. Keep configured inputs such as `desktop/build/native-extensions`.

For an offline macOS rebuild with prepared `node_modules` and resource payloads, use the cached Electron ZIP that matches `desktop/package.json`. Set `ELECTRON_ZIP` to its absolute path before running these commands. The bundled Python dependencies, PostgreSQL, Chromium, ripgrep and Code Mode resources must already match their pinned inputs.

```sh
export UV_OFFLINE=1 npm_config_offline=true ELECTRON_BUILDER_OFFLINE=true
npm --prefix frontend run build:desktop
.venv/bin/python desktop/scripts/prepare_resources.py application
.venv/bin/python desktop/scripts/prepare_resources.py validate
.venv/bin/python desktop/scripts/smoke_resources.py
npm --prefix desktop run package -- --mac dmg --arm64 --publish never --config.electronDist="${ELECTRON_ZIP:?Set ELECTRON_ZIP to the cached Electron ZIP}"
```

To rebuild one resource, use `mise run --force desktop:postgres` or `mise run --force desktop:python-dependencies`. Custom PostgreSQL extensions use `mise run --force desktop:postgres -- --extension-lib /path/to/lib --extension-share /path/to/extension`; rerun it when those inputs change. Do not patch SDK caches or alter payload checksums to reuse stale resources.

```sh
mise exec -- .venv/bin/python -m pytest -m 'not postgres'
mise exec -- npm --prefix frontend test
mise exec -- npm --prefix desktop test
mise exec -- npm --prefix desktop run test:startup
mise exec -- .venv/bin/python -m pytest -q desktop/scripts/test_build_cache.py desktop/scripts/test_build_platform.py
```

Database fixtures and native Linux checks: [tests/linux/README.md](tests/linux/README.md). Use `.venv/Scripts/python.exe` for Python commands on Windows. To run the development shell with prepared resources, use `mise exec -- npm --prefix desktop start`.

Use `mise exec -- npm --prefix desktop run test:windows` for Windows host desktop tests. This shares the Windows CI entry point and checks shell font packaging. The full desktop suite above also exercises POSIX scripts, permissions and symlinks; run it in full on macOS or WSL/Linux.

The Electron archive includes only startup fonts (Inter, Noto Sans SC and Gelasio). Workbench fonts, including all MiSans weights, live in the Python package renderer assets; Windows carries these in its WSL payload. Keep the startup page independent of WSL, and do not add workbench-only fonts to the Electron archive.

## Releases

The current source version is `0.3.0`. Keep the Python package, CLI, Electron, frontend and lockfiles aligned. Stable versions use the same number throughout. For prereleases, npm suffixes `-alpha.N`, `-beta.N` and `-rc.N` correspond to Python `aN`, `bN` and `rcN`.

Check versions with `mise exec -- uv run --no-sync python desktop/scripts/release_artifacts.py check --tag v0.3.0`. Add `--resources desktop/resources` to verify the bundled Python runtime.

The manual Native Desktop Packages workflow and `release_artifacts.py assemble/draft` require all four installers. The tag determines the draft’s release channel. Publication is a separate action. For local macOS installation, build with electron-builder’s `--mac --arm64 --dir --publish never` and verify the app signature.

Desktop reset and explicit uninstall follow the [current maintenance contract](archived_docs/DESKTOP_DATA_RESET_IMPLEMENTATION.zh.md). Startup notifications reuse the workbench toast component; `npm --prefix frontend run build:startup` builds that shell entry, including in the Windows resource task. Run `mise exec -- .venv/bin/python desktop/scripts/smoke_reset.py` to verify incompatible-baseline reset and fresh initialization with a temporary home and bundled PostgreSQL, without reading personal settings.
