# 本 fork 的操作规则 · 运行环境与 PM 迁移

## R8 · 同步合并 ≠ 安装迁移（2026-09-26 事故）

上游把安装/依赖所有权交给了 `pm/`（统一包管理器）。本 fork 用 `git merge` 同步、**从未跑过 `hermes install` / `hermes update`**。2026-09-26 12:20 实测本机状态（区分两层，别把"目录不存在"当判据）：

| 层 | 状态 | 证据 |
|---|---|---|
| 引导层 | **已就位** | `~/.hermes/tools/` 有 `python-3.14.7+20260901-linux-x64`、`uv-0.12.3`、`tirith-0.4.2`；`~/.hermes/installs/<key>/bootstrap/default.json` 记 `bootstrappedAt` / `identity=<HEAD>`；仓库内 shim `<repo>/.hermes/bin/hermes` 存在（`~/.hermes/bin/hermes` 不存在，`expose_cli written: []`） |
| 依赖层 | ~~未提交~~ → **2026-09-26 12:23 已提交** | 落点是 `installs/<key>/environments/<hash>/venv`（**384 MB / 215 包**），旁边有 `inputs/{pyproject.toml,uv.lock,pm/lock.json}` + `facts.json`；是 editable 安装，`hermes_constants` 解析到**活的 git 检出**（改代码不需重装，只有依赖变化才要）。**判据别搞错**：`pm-runtime/generations/<hash>/` 那个 2.5 MB 的目录是 **PM 自举环境**（`site-packages` 只有 `_virtualenv` `packaging` `ruamel.yaml` `tomli_w` `truststore`），**不是** Hermes 依赖树，它对不对与迁移是否完成无关 |

判据：`du -sh <generation>` + 数 `site-packages` 项数。只有引导包 = 依赖层未提交。

后果：任何**走 PM launcher 的启动路径**（systemd unit → `.hermes/bin/hermes`、`hermes` shim、桌面端）会立刻失败：

```
hermes: no dependency environment is committed for this install; run `hermes pm repair`
```

根因代码 `pm/environments.py::_require_own_dependencies()`：

- `sys.prefix != sys.base_prefix`（**venv 解释器**，如 `.venv`/`venv`）→ 放行（"a venv interpreter carries its own packages"）
- 跑在 **store Python**（`~/.hermes/tools/python-3.14.*`）且无已提交环境 → `raise RuntimeError(...)`

这解释了为什么 `.venv/bin/python -m hermes_cli.main …` 一直好用，而 PM shim 一用就死。

**规则**：`git merge` 之后若要恢复 PM 启动路径，必须补一步 **`hermes pm install`**（建 3.14 依赖环境）。在那之前**不要让 systemd unit 指向 PM shim**。

## R9 · gateway 服务现状与保护性 drop-in

- **现状（2026-09-26 12:33 起，已收口）**：drop-in 已删除（备份在 `/tmp/rb/dropin.conf.disabled`），unit 的 `ExecStart = "<repo>/.hermes/bin/hermes" "gateway" "run"`（PM shim），网关跑在 **PM 运行时**（store Python 3.14.7），`served_profiles` = 7 个。
- 触发点（历史）：`hermes gateway restart` 会把 unit 的 ExecStart **重写为 PM shim**（日志 `↻ Updated gateway user service definition to match the current Hermes install`）；在无 PM 环境时 → `Restart=always / RestartSec=5` 崩溃循环（实测 5 秒一次，`NRestarts` 冲到 34）。
- 历史保护（现已废，仅作回滚材料）：`10-fork-legacy-interpreter.conf` 曾把 ExecStart/ExecStop/ExecStopPost 覆盖回 `.venv/bin/python …`。**回滚时不要再用 `.venv`** —— 它是 **Python 3.11.14**：缺 `mcp`（4 个 MCP server 全挂 `tools.mcp_tool has no attribute 'StdioServerParameters'`）、缺 `_cffi_backend`（插件 `wecom-platform` 加载失败）、SQLite 3.50.4 有 WAL 缺陷、`Weixin: aiohttp/cryptography not installed`。要用 `venv`(3.12) 或 PM 环境。
- **`hermes gateway status` 的 `⚠ Installed gateway service definition is outdated` 是假警报**：`systemd_unit_is_current()` 的 diff 实测只有一行 `LD_LIBRARY_PATH`（installed = 生成 unit 时的 shell 值，expected = **执行 status 的那个 shell** 的值）—— `generate_systemd_unit` 会把调用者 shell 的 `LD_LIBRARY_PATH` 烘进 unit。**不要为消警告去 refresh**（会把 `miniconda3/lib` 换成 `/usr/lib/wsl/lib`）。
- **判活永远不用 `gateway list` / `gateway stop`**：`gateway/status.py:609-613` **有意**把 `python -c <src> … gateway run` 判为"非网关进程"（#107002），而 PM shim 正是这种形式，且 `~/.hermes/gateway.pid` 不存在 → `gateway list` 会误报全部 profile「not running」。**改用**：

  ```bash
  systemctl --user show hermes-gateway.service -p ActiveState -p SubState -p MainPID -p NRestarts
  python3 -c "import json;d=json.load(open('$HOME/.hermes/gateway_state.json'));print(d['pid'],d['gateway_state'],d['served_profiles'])"
  ```

  同理**不要**用 `gateway run --replace`：它不认正在跑的实例 → 可能双实例抢同一 bot token → flap loop。
- **删除条件**：`hermes pm install` 成功 **且** **`<repo>/.hermes/bin/hermes --version`** 能跑（注意：unit 指的是**仓库内** shim，不是 `~/.hermes/bin/`；后者不存在）→ 删 drop-in → `daemon-reload` → `restart`。若 shim 仍报 `no dependency environment is committed`，说明依赖层仍未提交，**保留 drop-in**。
- 重启 gateway 的标准动作与**必做复核**（`hermes gateway restart` 可能报 `⚠ User service did not become active within 155s`）：

  ```bash
  systemctl --user show hermes-gateway.service -p ActiveState -p SubState -p NRestarts -p MainPID
  journalctl --user -u hermes-gateway --since '3 min ago' --no-pager | tail -40
  ```

  若 `SubState=auto-restart` 或 `NRestarts` 在涨：**先 `systemctl --user stop` 掐断**，再查 `ExecStart` 指向，不要空等。

## R10 · Python 环境与测试

- 官方激活：`source ./activate`（bash/zsh）或 `. .\activate.ps1`；`deactivate` 精确还原。
- **禁止**用裸 `pip`/`uv` 改 Hermes 环境（上游 AGENTS.md 规则）；PM 拥有依赖，改 `pyproject.toml` 后跑 `hermes pm lock`。
- 上游要求 Python **3.14**（`.python-version`）；`[tool.uv] environments = ["python_version >= '3.14'"]`。
- **测试环境已建（2026-09-26 16:24）**：`~/.hermes/installs/<key>/test-environment`（Python 3.14 + `dev`+`test` 组 + pytest）。**直接跑 `scripts/run_tests.sh <paths>` 即可** —— 它会在环境缺失/过期时自动激活构建（实测：一次运行同时建好 PM 环境与测试环境）。
- **不要再用遗留 venv 跑测试**（`venv` 3.12 / `.venv` 3.11）：R13 的 3.14 site-packages 注入会让它们崩在二进制扩展上。
- 实测基线（2026-09-26）：desktop 相关 6 个文件 **105 passed / 0 failed / 15 skipped**（跳过项为 macos/windows lane，属预期）；runner 自报 CI 等价形态 `(TZ=UTC LANG=C.UTF-8 PYTHONHASHSEED=0; clean env)`、`-j 12`、per-file subprocess 隔离。
- **跑整目录 / 整套测试必须用隔离 dev home**：本机 PM store 与测试环境都落在真实 `~/.hermes` 下，而 `tests/home_io_guard.py` 拒绝对真实 home 的任何文件 I/O → 会产生 **~95 个假失败**（`TEST BUG: file I/O against the REAL hermes home`）。正确命令：

  ```bash
  HERMES_HOME="$HOME/hermes-dev-data" HERMES_RUNTIME_DIR="$HOME/hermes-dev-data/tools" \
    scripts/run_tests.sh tests/hermes_cli/
  ```

  实测对照（同日、同代码、同机器）：生产 home **12935 passed / 95 failed** → 隔离 dev home **13034 passed / 4 failed**。dev home 占 ~2.2 GB。
  单文件/小范围定向测试直接在生产 home 跑即可（不触碰 store 的测试不受影响，如 desktop 那 6 个文件 105 全绿）。

## R11 · 记录义务

- 每轮同步、每次事故/修复，都在 `DEVELOPMENT_LOG.md` **顶部**新增条目（倒序，最新在上），必含：背景（数字）、流程、冲突与取舍、验证结果、**下次同步的注意点**、**待办**。pre-commit 钩子会自动备份到 `~/.hermes/doc-backups/`。
- 数字要写可复算的原始量（behind/ahead 的节点数、文件数、`+N/−M`、测试通过/跳过数），不要只写结论。
- 「待办」里未执行的动作要标明**为什么没自动做**（例：微信桥是用户正在用的通道，不自动重启）。

## R12 · 环境变更必须先建回滚包

任何会动**运行中的网关 / systemd unit / 凭据作用域 / PM 依赖树**的操作之前，先建回滚包（保存到 `/tmp/rb/<ts>/`，并把路径写入 `/tmp/rb/LATEST`）：

```bash
D=/tmp/rb/$(date +%Y%m%d-%H%M%S); mkdir -p $D
cp -a ~/.hermes/.env $D/env.default; cp -a ~/.hermes/config.yaml $D/config.yaml
cp -a ~/.hermes/gateway_state.json $D/ 2>/dev/null
for p in <每个 sub-profile>; do cp -a ~/.hermes/profiles/$p/.env $D/env.$p; cp -a ~/.hermes/profiles/$p/config.yaml $D/config.$p.yaml; done
cp -a ~/.config/systemd/user/hermes-gateway.service $D/unit.service
cp -a ~/.config/systemd/user/hermes-gateway.service.d/10-fork-legacy-interpreter.conf $D/dropin.conf
systemctl --user show hermes-gateway.service -p ActiveState -p SubState -p MainPID -p NRestarts | tee $D/state.txt
```

回滚三条路径（从轻到重）：
1. **配置级**：还原 `.env`/`config.yaml` → `hermes config set gateway.multiplex_profiles false` → 重启 gateway。
2. **启动级**：还原 drop-in → `systemctl --user daemon-reload` → `systemctl --user restart hermes-gateway`。
3. **兜底**：`systemctl --user stop hermes-gateway`，再手工 `<repo>/.venv/bin/python -m hermes_cli.main gateway run` 保活（它是 venv 解释器，天然绕过 PM 检查），排查后再交还 systemd。

⚠ 每步之后**立刻验活**：`systemctl --user show hermes-gateway.service -p ActiveState -p SubState -p NRestarts -p MainPID` + `journalctl --user -u hermes-gateway --since '3 min ago' --no-pager | tail -40`；`SubState=auto-restart` 或 `NRestarts` 在涨就先 stop。
⚠ 唯一不可自动回滚的是**成功执行后的 multiplex 折叠**（官方无 rollback 命令）——但它等价于"还原 6 个 profile 的 .env + `multiplex_profiles: false` + 重启"，属路径 1。

## R13 · 本机一切 Hermes 入口必须走 PM shim（3.14）

**根因**：`hermes_bootstrap` 在进程启动时把**已提交的 PM 环境**（`installs/<key>/environments/<hash>/venv/lib/python3.14/site-packages`）注入 `sys.path`。于是**任何非 3.14 解释器跑 `hermes_cli.main`，一碰二进制扩展就崩**：`No module named 'pydantic_core._pydantic_core'`（fastapi/pydantic）、缺 `mcp`、缺 `_cffi_backend`。仓库里遗留的 `venv`(3.12) / `.venv`(3.11) 都在此列。

**规则**：凡是启动 Hermes 的表面（systemd unit、桌面端后端、菜单项），一律用 **`<repo>/.hermes/bin/hermes`**：

```bash
# 桌面端（`main_desktop.py` 已自动设置 HERMES_DESKTOP_HERMES 为 shim；显式覆盖仍优先）
<repo>/.hermes/bin/hermes desktop --skip-build
# 任何 unit 的 ExecStart
ExecStart=<repo>/.hermes/bin/hermes dashboard --port 9119 --no-open
```

**已收口的四处（2026-09-26）**：`hermes-gateway.service`、`hermes-webui.service`、桌面端后端（两处代码补丁：`main_desktop.py` 默认 `HERMES_DESKTOP_HERMES`、`linux_desktop_entry.py` 优先进程内 shim）、应用菜单项 `hermes.desktop`。

**排查口诀**：看到 `pydantic_core._pydantic_core` / `mcp` / `_cffi_backend` 缺失的报错，**先查启动命令的解释器版本**，不要去 pip 装包。

## R14 · JS 依赖安装固定走 pnpm 12.15.0 + PM store 的 Node 26.15.1（2026-11-06 改定；node pin 2026-12-19 起 26.15.1）

**背景：上游已从 npm 迁移到 pnpm**（`53a6ced422` `chore/pnpm-switch`）。`package-lock.json` 与 `.npmrc` 已被删除，取而代之 `pnpm-lock.yaml` + `pnpm-workspace.yaml`（`engineStrict` / `minimumReleaseAge: 20160` / `sideEffectsCache: false` / `strictDepBuilds: true` 全在里面）。根 `package.json` 的 `preinstall` 会 `exit(1)` 拒绝任何非 pnpm 安装。

**版本门（2026-11-13 起改形）**：`devEngines.packageManager` **已被上游删除**。现在由三处合成：
- 根 `package.json` 的 `engines.pnpm = "^12"` → pnpm ≤11 直接 `ERR_PNPM_UNSUPPORTED_ENGINE`
- `engines.npm` 的**值本身是一句拒绝提示**（`npm is refused here: run pnpm install --frozen-lockfile at the repository root`）
- 根 `preinstall` 从 **`pm/lock.json` 的 `packages.pnpm.version`** 读出 pin 并**精确比对**（不是范围）：`ua === 'pnpm/' + pin` 才放行。**当前 pin = `12.15.0`，node pin = `26.15.1`**（第四十九轮起；此前 26.12.1），与本机完全相同。
  ⚠ 这条是**精确匹配**（不是 semver）→ 升级 pnpm 必须同时改 `pm/lock.json`，否则 `pnpm install` 直接 exit 1。

**本机布局（2026-11-06 定案，零额外安装已就位）**：
- node 26.15.1：`~/.hermes/tools/node-26.15.1-linux-x64`（`engines.node = ">=26"`）
- pnpm 12.15.0：`~/.hermes/tools/pnpm-12.15.0-linux-x64`，`bin/pnpm` → `../pnpm`（57 MB native 二进制）
  - 安装方式：`npm install --prefix <该目录> pnpm@12.15.0`。npm 12 的 allowScripts 会**跳过** pnpm 的 `install.js`，但包内已自带 linux-x64 二进制。
  - ⚠ **该目录会被 PM 重布局**（2026-11-13 实测）：PM 重新装 tools 时把二进制直接放到目录根（`pnpm`、`dist/`、`package.json`），**`node_modules/` 与 `bin/` 都不再有** → 我们的 `bin/pnpm` symlink 随之消失，`pnpm --version` 回落到系统 `/usr/local/bin/pnpm` 的 **10.28.2** → `ERR_PNPM_UNSUPPORTED_ENGINE`（`expected ^12, got 10.28.2`）。**修法**：`mkdir -p <dir>/bin && ln -sf ../pnpm <dir>/bin/pnpm && ln -sf ../pnpm <dir>/bin/pnpx`。
- 系统 `/usr/local/bin/pnpm` 是 **10.28.2，不满足**；只有 PATH 前缀正确时才不会被它抢先。

**规则**：安装 + 运行 tsc/oxlint/vitest/build 一律用同一条 PATH 前缀：

```bash
export PATH="$HOME/.hermes/tools/node-26.15.1-linux-x64/bin:$HOME/.hermes/tools/pnpm-12.15.0-linux-x64/bin:$PATH"
pnpm install --frozen-lockfile
```

❌ 不要 `npm ci` / `npm install`：`preinstall` 会直接拒绝。

**⚠ npm → pnpm 迁移必须清空旧树（2026-11-06 实测事故）**：第一次 `pnpm install` 只在旧 npm 树**旁边**建了 `.pnpm/` 与 symlink，**没有**清理 npm 留下的 760 个真实目录（含 `node_modules/@assistant-ui/core`）。后果不是报错而是**静默错位**：
- `scripts/patch-assistant-ui-render-loop.mjs` 的 `resolveTarget()` 先命中根 `node_modules`，读到**陈旧的已打补丁副本** → 打印 `already applied`（假阳性），而 desktop 实际用的 `.pnpm` 副本**没有补丁** → 渲染环 bug 会静默回来。
- 正确姿势：先 `rm -rf node_modules apps/*/node_modules ui-tui/node_modules ui-tui/packages/*/node_modules web/node_modules tests-js/node_modules`，再 `pnpm install --frozen-lockfile`（store warm 时 5.4s）。
- 补丁落点也随之改变：pnpm 严格隔离下 `@assistant-ui/core` **只在** `apps/desktop/node_modules/`，不在根；写入会穿透 symlink 改 content-addressable store 里的真实文件（`sideEffectsCache: false` 只保护依赖构建脚本，不保护这个）。
- **`@assistant-ui/core` 上游仍 pin 0.2.23（未修）→ 补丁不可删**；脚本检测到 `shallowEqualOrUndefined` 才会自动转 no-op。

**⚠ 增量 `pnpm install` 会留下不完整 store（2026-11-13 实测，最隐蔽的坑）**：在已有 `node_modules` 的树上跑 `pnpm install --frozen-lockfile`，返回 `PNPM_RC=0 / Done in 7.2s`，但 `.pnpm` 只有 **357** 项（完整应为 **1121**），`apps/desktop/node_modules/electron`、`react` 的 symlink **全部断链**（目标不存在）→ desktop `typecheck` 爆 **19961 行** `TS2307: Cannot find module 'electron' / 'react' / 'nanostores'`。
判据与修法：
```bash
ls node_modules/.pnpm | wc -l          # 完整应为 1121；只有几百 = 残缺
test -e apps/desktop/node_modules/electron/package.json || echo "断链"
# 修：清树重装（5.5s，store warm）
rm -rf node_modules apps/*/node_modules ui-tui/node_modules ui-tui/packages/*/node_modules web/node_modules tests-js/node_modules
pnpm install --frozen-lockfile          # → .pnpm = 1121
```

**⚠ `tests-js` 的项目名是 `@hermes/root-tests`**（不是目录名）：`pnpm install --filter tests-js` 会 `Scope: 0 of 8 workspace projects` 什么都不装；要用 `--filter @hermes/root-tests...` 或 `--filter ./tests-js`。上游 `apps/desktop/tsconfig.electron.json` 现在会把 `tests-js/**` 纳入检查，该 workspace 缺 `node_modules` 时同样是成片的 `TS2307`（`@playwright/test`、`vitest`、`zod`、`js-yaml`）。

**实测（2026-11-06 第四十二轮）**：pnpm 12.15.0 + node 26.12.1 → `pnpm install --frozen-lockfile` 覆盖全部 8 个 workspace、1121 包、16.9s，`✓ Lockfile passes supply-chain policies (1209 entries in 11.4s)`；清树重装 5.4s，postinstall 打印 `✓ assistant-ui render-loop patch: applied to @assistant-ui/core`。

**实测（2026-11-13 第四十三轮）**：同版本；清理重装 5.5s → `.pnpm` 1121，`MARKER=1`（store 里的补丁仍在，postinstall 打印 `already applied` 是**真**的，不是假阳性 —— 假阳性只在根 `node_modules` 有陈旧 `@assistant-ui` 时出现）。随后 desktop `typecheck` 0 error、`eslint --quiet` RC=0、vitest 30 passed、web/ui-tui typecheck+lint 全 RC=0、web build 5.08s、desktop build 51.19s。

**实测（2026-12-04 第四十六轮，eslint→oxlint 切换）**：lockfile 变了（757 行）→ 清树重装 `11.8s` → `.pnpm` **1107**（比上轮的 1121 少 14，因为 eslint 全家 + globals 被删，换了 `oxlint 1.94.0`/`oxlint-tsgolint`/`tsrs`），`electron` 链接完好，postinstall 打印 `✓ assistant-ui render-loop patch: applied`。8 步链总耗时 **2 分 59 秒**：pytest 352 passed → `uv lock --check` → pnpm → typecheck → lint → vitest 20 passed → web build 6.44s → desktop build。`.pnpm` 的期望值随 lockfile 变，**判据是 `electron`/`react` 等 symlink 不断链**，不是那个数字。

**历史（npm 时代，仅作回滚材料）**：2026-10-30 ~ 11-05 用 `~/.hermes/tools/npm-12.0.2-linux-x64` + `engines.npm = "<11.10.0 || >=11.17.0"`，`npm ci` = 1288 包 / 44s。上游已删掉 `engines.npm` 与那份 `.npmrc`，**不要再照那套执行**。

**pre-commit 的 lint python（2026-11-13 改形）**：上游把 `lefthook.yml` 的 `lint python` 从 `ruff check …` 改成 **`just ruff {staged_files}`**（`justfile` 里 `ruff +files:` 再转 `scripts/hermes-python -m scripts.code_health.ruff_runner check --config ruff.pre-commit.toml`）。`just` 不在 PATH 时 commit 会以 `sh: 1: just: not found` / exit 127 失败。已装 shim：

```bash
ln -sf ~/.hermes/tools/just-1.59.0-linux-x64/just ~/.local/bin/just   # ~/.local/bin 已在 PATH
```

`~/.local/bin/ruff` 的旧 shim 仍可保留（`just ruff` 走的是 `scripts/hermes-python`，不依赖它）。实测（2026-11-13）`just ruff` 打印 `All checks passed!`。

⚠ 同步会整体 stage 数千文件时，lefthook 会检查**全部** staged 文件（不只是你改的那几个），上游旧代码在新 pin 下可能命中新规则（2026-10-17 实测 3 处 UP：`Optional["threading.Event"]`、`Dict`、`timezone.utc`）。大合并仍建议 `--no-verify`，但**独立的定向 typecheck/lint 一步都不能省**。


**不要点桌面端的 "Install Hermes locally"**：它跑官方 `install.sh` 分阶段流程，会克隆**上游**仓库到 `~/.hermes/hermes-agent`（不是本 fork），留成半成品后会让桌面端一直卡在首次运行界面（2026-09-26 已发生一次，清除见第九轮日志）。

## R15 · Cline 终端里跑 `scripts/run_tests.sh` 会把终端 shell exec 掉（2026-11-27 定案）

**症状**：跑完 `scripts/run_tests.sh` 后 `run_commands` 连续多次 300s 无输出，连 `echo hello` 都不返回；`editor` / `read_files` 全部正常；Kill All Terminals 立刻恢复。第四十四、四十五轮各踩一次。

**根因**（不是机器问题：实测 PTY `22/4096`、僵尸/挂起进程 `0/0`、负载 1.42）：Cline 的交互 shell 里 `__HERMES_ACTIVATED` 永远是 unset → `scripts/_activation.sh:90` 的 `hermes_activation_current` 返回 1 → `scripts/run_tests.sh:243` 执行

```bash
exec "$SCRIPT_DIR/run-in-hermes-env" "$BASH" "${BASH_SOURCE[0]}" "$@"
```

`scripts/run-in-hermes-env:32` 再 `exec "$@"` → **那个带 `shellIntegration-bash.sh` 的 bash 进程被替换成测试解释器**。VS Code 的“命令结束”标记由该 shell 发出，进程没了 → 标记永不到达 → 每条命令都按超时处理。⚠ **命令实际都执行了**（日志文件照样生成、git 状态正确），只是回执丢失。

**规则**：

1. **`scripts/run_tests.sh` 与任何 build 一律后台跑，不要占 Cline 终端**：

   ```bash
   setsid nohup bash -c 'cd <repo> && scripts/run_tests.sh <paths> > /tmp/x.log 2>&1' </dev/null >/dev/null 2>&1 & disown
   ```

   之后**只用 `read_files` 轮询 `/tmp/x.log`**（脚本内可再 `exec > log 2>&1`）。2026-11-27 实测：8 步验证链（pytest×2 → `uv lock --check` → `pnpm install` → typecheck → oxlint → vitest → web build → desktop build）一次跑完，3 分 18 秒。
2. **不要 `pkill -f 'run_tests.sh'`**：`bash -c "pkill -f 'run_tests.sh'"` 的命令行自身含该字符串 → pkill 杀掉自己所在的 shell，终端彻底失联。要杀就写精确 PID 或用 `[r]un_tests.sh` 方括号技巧。
3. **状态变更命令（`git commit` / `git push` / `systemctl restart`）执行后先核验再重试**：回执丢失 ≠ 没执行。核验用 `git log -1 --format='%h %s'`、`git rev-parse fork/main`、`systemctl --user show … -p ActiveState -p SubState -p MainPID`，或看命令自己写的日志文件。
4. **恢复**：VS Code 里 Kill All Terminals（或重启窗口）。新 shell 会带 `--init-file …/shellIntegration-bash.sh` 重新注入标记，立即恢复。

**判断口诀**：`run_commands` 全部超时 + `editor`/`read_files` 正常 → **先怀疑 PTY / shell 被 exec**，不要怀疑 git、磁盘、负载（这三项实测都正常）。与第四十四轮事故①同型，已两次复现。

