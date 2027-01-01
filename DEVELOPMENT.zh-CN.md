# 从源码构建 Pulsara

[English](DEVELOPMENT.md) · [安装说明](INSTALL.zh-CN.md) · [下载](https://github.com/plumliu/pulsara-agent/releases)

修改代码前请阅读 [AGENTS.md](AGENTS.md)。原生资源在目标系统构建；Windows 使用 WSL2 Ubuntu 中构建的 Linux 资源，以及 Windows 中构建的 Electron 界面。

MCP 网络所有权、可选资源模板发现和真实模型验收遵循 [MCP 本机网络与可选资源模板契约](archived_docs/PULSARA_MCP_HOST_NETWORK_AND_OPTIONAL_TEMPLATES_IMPLEMENTATION_SPEC.zh.md)。

## 构建工具

`mise.toml` 固定 Node.js 22.23.3、uv 0.13.4 和 protoc 34.0；`.python-version` 固定 Python 3.12.15，仓库 `.venv` 由 uv 管理。

- 原生构建：C 编译器、make、pkg-config、Bison 和 Flex。
- macOS 15+ Apple Silicon：Xcode command-line tools，以及 `brew bundle --file desktop/Brewfile` 中的依赖。
- Ubuntu：binutils、patchelf、xz-utils、libopenblas0 及下方系统包。不强制 Ubuntu 发行版本号，实际原生依赖仍须兼容。
- Windows：系统自带的 .NET Framework 编译器，用于构建 interop helper。

随包资源包括 PostgreSQL 17.9、pgvector 0.8.1、pg_search 0.26.1、Python 和 Playwright Chromium。pg_search 使用 macOS ARM64 Sequoia 与 Ubuntu Noble PG17 x86_64/ARM64 制品。

本地解码使用锁定的 PyAV wheel 和随包 FFmpeg 库，Pillow 负责拼图，pysubs2 处理 ASS 样式。可选云端服务使用 OpenAI 转写协议。在本机桌面数据库运行时，使用 `.venv/bin/python -m tests.dogfood.run_media_understanding_dogfood --model <已保存的视觉模型> --output output/media-acceptance/provider.json` 可在独立数据库和临时 home 中验证真实 Host 调用。验收范围见[媒体实现规格](archived_docs/PULSARA_VIDEO_UNDERSTANDING_IMPLEMENTATION_SPEC.zh.md)。

## macOS

在仓库根目录运行：

```sh
brew bundle --file desktop/Brewfile
mise trust
mise install
mise run --jobs 1 desktop:package
```

DMG 位于 `desktop/release`。只生成未封装应用时，先运行 `mise run --jobs 1 desktop:verify`，再运行 `mise exec -- npm --prefix desktop run package:dir`。递归 ad-hoc 签名与严格应用包校验交给 electron-builder（`mac.identity: "-"`）；不要设为 `null` 跳过签名，否则可能保留缺少资源封装的 Electron 链接器签名。预览版沿用现有非 hardened runtime 行为。Developer ID 签名与 Apple 公证需要单独配置。

本地开发 Computer Use 时，安装桌面依赖后运行 `npm --prefix desktop run prepare:computer`。`npm --prefix desktop start` 已包含这一步。脚本构建 Swift helper，核验仓库内的 Electron 应用，并为新安装后只有链接器签名的 `desktop/node_modules` 内的 Electron 应用补齐 ad-hoc 签名。已有有效签名和缓存的 Electron ZIP 保持不变。用 `desktop/native/computer-use/build.sh test` 运行隔离的 Swift 测试。实机测试见 [macOS 验收说明](computer_use/rig/README.zh.md)。

上传 DMG 前，运行 `hdiutil verify`，只读挂载，并用 `ditto` 将应用复制出来，对复制后的应用执行 `codesign --verify --deep --strict --verbose=2`，同时确认存在 `Contents/_CodeSignature/CodeResources`。签名后不得再修改应用。Gatekeeper 信任是另一项检查，ad-hoc 签名不提供 Developer ID 身份或 Apple 公证。

隔离首次启动时，使用真实规范路径下的私有数据目录，路径长度须满足 Unix socket 限制。macOS 的 `/var`、`/tmp` 是 `/private/var`、`/private/tmp` 的别名，后端会拒绝带路径别名的运行目录。版本检查使用随包 Python/CLI 入口；`--pulsara-cli` 是 Linux 可执行包装器的参数，不是 macOS 图形应用参数。

## Windows + WSL2

准备同一提交的两份 checkout：Linux 仓库位于 WSL 的 ext4 文件系统，Windows 仓库位于 Windows。各自使用独立的 `.venv` 和 `node_modules`。

在 WSL2 Ubuntu 中装好原生构建依赖后运行：

```sh
mise trust
mise install
mise run --jobs 1 desktop:verify
mise run --jobs 1 desktop:wsl-payload
```

将 `desktop/build/wsl-payload/payload.tar` 和 `manifest.json` 复制到 Windows 仓库的 `desktop/resources/wsl-payload/`，再在 PowerShell 中运行：

```powershell
mise trust
mise install
mise run --jobs 1 desktop:windows-package
```

EXE 位于 `desktop/release/Pulsara-<版本>-windows-x64.exe`。构建会校验 payload 版本与摘要，并编译 Windows helper。安装和数据位置见 [INSTALL.zh-CN.md](INSTALL.zh-CN.md)。

## 原生 Ubuntu

Ubuntu 原生 x64/arm64 桌面验收仍延期。本地构建先安装 mise，再以普通用户运行：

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

ARM64 用户换用 arm64 文件名。容器构建使用同一任务图：

```sh
docker buildx build --platform linux/arm64 --target installer \
  --output type=local,dest=desktop/release/linux-arm64 \
  -f desktop/build-environment.Dockerfile .
```

amd64 使用 `linux/amd64` 和独立输出目录。Docker 只用于构建，不是运行依赖。

## 增量构建与检查

macOS 日常调试先退出安装版，再用 `mise run desktop:dev`。它重建应用资源，复用项目内签名有效的 Electron 宿主。只要 Electron.app 不变，改前端、Python 或 Swift 不会重签宿主。授权归属于开发宿主，与安装版隔离。重装依赖或升级 Electron 后需复查。开发宿主能加载项目代码，只给可信开发环境授权。

反复测试安装包时，若已有稳定的签名证书，运行 `security find-identity -v -p codesigning`，用相同的证书标识替换下方变量。资源准备好后执行 `npm --prefix desktop run package:dir -- --mac --arm64 --publish never --config.mac.identity="$SIGNING_IDENTITY" --config.forceCodeSigning=true`。用 `codesign -d -r- /Applications/Pulsara.app` 和新包核对指定要求。未指定身份的预览包采用 ad-hoc 签名，重新构建后系统可能要求重新授权。参阅 [Apple TN3127](https://developer.apple.com/documentation/technotes/tn3127-inside-code-signing-requirements)。

如果更换签名后系统开关仍开着，重启后 Pulsara 的「设置 → 通用 → 系统权限」却仍缺少屏幕录制权限，请在 macOS「隐私与安全 → 录屏与系统录音」中移除旧的 Pulsara 条目，用加号重新添加当前的 `/Applications/Pulsara.app`，按系统提示重新打开并复查。单纯切换开关可能保留旧签名要求。

验收时实际截取一个测试窗口。即使预检通过，macOS 在直接捕捉窗口时仍可能显示绕过系统窗口选择器的提醒。Pulsara 按目标窗口 ID 请求静态图片，不采集音频。系统提醒由 macOS 管理。

运行 `npm --prefix frontend ci` 后，用 `.venv/bin/python tools/generate_code_mode_sdk.py` 生成 [Code Mode API](src/pulsara_agent/bundled_skills/pulsara-code-mode/references/tool-calling/api/index.md) 和 [Computer Use 声明](src/pulsara_agent/bundled_skills/pulsara-computer-use/SKILL.md)。桌面操作说明、链接和示例在 Computer Use 技能入口与主题页编辑。生成器从 [computer.d.ts](computer_use/computer.d.ts) 更新各页 TypeScript 声明并核对运行时方法覆盖。运行 `.venv/bin/python -m pytest -q tests/test_computer_use_docs.py` 可离线联编 Cell 示例，验证权限切换时的输入前缀连续性。桌面安装、原生操作与真实模型任务须按[验收要求](PULSARA_COMPUTER_USE_IMPLEMENTATION_SPEC.zh.md#12-覆盖与验收)单独验证。

`src/pulsara_agent/desktop_app/static/` 由 Vite 生成，不受 Git 追踪，也不进入源码归档。`desktop:application` 依赖 `desktop:renderer`，桌面打包会先生成前端，再创建应用 wheel；Hatch 显式把生成目录加入 wheel，缺少前端时明确报错，避免生成没有界面的安装包。开发用 editable 安装可先于前端构建。单独构建 wheel 时，按原流程准备原生依赖，运行 `npm --prefix frontend ci` 和 `npm --prefix frontend run build:desktop`，再用 uv 构建 wheel。

`desktop:application` 在临时目录构建应用 wheel，构建和安装时都给 uv 传入 `--no-cache`。开发用 editable 安装直接使用源码目录里已准备好的原生工具。第三方依赖下载和 mise 任务仍使用缓存。标准 `desktop:verify`、`desktop:package` 任务包含资源冒烟检查。

连续构建时可复用输入未变的资源。本机重装后先验证已安装的应用，再清理旧应用副本和本次生成的临时产物。保留本机配置引用的构建输入，例如 `desktop/build/native-extensions`。

在 macOS 上离线重建时，可以使用已准备好的 `node_modules` 和随包资源。先将 `ELECTRON_ZIP` 设为与 `desktop/package.json` 中版本匹配的本地 Electron ZIP 的绝对路径。随包 Python 依赖、PostgreSQL、Chromium、ripgrep 和 Code Mode 资源也需与锁定版本一致。

```sh
export UV_OFFLINE=1 npm_config_offline=true ELECTRON_BUILDER_OFFLINE=true
npm --prefix frontend run build:desktop
.venv/bin/python desktop/scripts/prepare_resources.py application
.venv/bin/python desktop/scripts/prepare_resources.py validate
.venv/bin/python desktop/scripts/smoke_resources.py
npm --prefix desktop run package -- --mac dmg --arm64 --publish never --config.electronDist="${ELECTRON_ZIP:?请设置本地 Electron ZIP 路径}"
```

单项重建使用 `mise run --force desktop:postgres` 或 `mise run --force desktop:python-dependencies`。自定义 PostgreSQL 扩展使用 `mise run --force desktop:postgres -- --extension-lib /path/to/lib --extension-share /path/to/extension`，外部输入变化后重新运行。不要修改 SDK 缓存或更改 payload 摘要来复用旧资源。

```sh
mise exec -- .venv/bin/python -m pytest -m 'not postgres'
mise exec -- npm --prefix frontend test
mise exec -- npm --prefix desktop test
mise exec -- npm --prefix desktop run test:startup
mise exec -- .venv/bin/python -m pytest -q desktop/scripts/test_build_cache.py desktop/scripts/test_build_platform.py
```

数据库夹具和原生 Linux 检查见 [tests/linux/README.md](tests/linux/README.md)。Windows 的 Python 命令改用 `.venv/Scripts/python.exe`。资源准备好后，运行 `mise exec -- npm --prefix desktop start` 启动开发界面。

Windows 宿主的桌面测试使用 `mise exec -- npm --prefix desktop run test:windows`，与 Windows CI 共用入口，并检查实际 shell 字体打包。上面的桌面全量测试包含 POSIX 脚本、权限及符号链接行为，应在 macOS 或 WSL/Linux 中完整运行。

Electron 壳只打包启动页需要的 Inter、Noto Sans SC 和 Gelasio。工作台字体（含 MiSans 全字重）随 Python 包的前端静态资源分发，Windows 将其放在 WSL payload 中。启动页必须独立于 WSL；工作台专用字体不再复制进 Electron archive。

## 发布

当前源码版本为 `0.3.0`。Python 包、CLI、Electron、前端和锁文件需对应同一版本。正式版直接使用相同的版本号。预发布版将 npm 的 `-alpha.N`、`-beta.N`、`-rc.N` 分别对应到 Python 的 `aN`、`bN`、`rcN`。

用 `mise exec -- uv run --no-sync python desktop/scripts/release_artifacts.py check --tag v0.3.0` 核对版本。加上 `--resources desktop/resources` 可同时检查随包 Python。

手动触发的 Native Desktop Packages 工作流和 `release_artifacts.py assemble/draft` 需要四个平台安装包。草稿按标签区分正式版与预发布版。公开发布要单独确认。仅在本机安装 macOS 应用时，用 electron-builder 的 `--mac --arm64 --dir --publish never` 构建并校验签名即可。

桌面重置与显式卸载遵循 [当前维护合同](archived_docs/DESKTOP_DATA_RESET_IMPLEMENTATION.zh.md)。启动页的 toast 复用工作台组件，`npm --prefix frontend run build:startup` 生成桌面启动资源；Windows 资源任务也会构建该入口。`mise exec -- .venv/bin/python desktop/scripts/smoke_reset.py` 使用临时 home 和随包 PostgreSQL 验证不兼容基线、重置与全新初始化，不读取个人配置。
