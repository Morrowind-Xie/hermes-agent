# 本 fork 的操作规则 · 私有 delta 与复核清单

## R4 · fork 本地文件（上游无对应物，必须存在且被引用）

| 文件 | 作用 |
|---|---|
| `hermes_cli/cli_bridge_mixin.py` | 微信↔TUI 桥：bridge 状态字段、`/bridge` 分发、启动自动恢复、工具进度通知、对话镜像同步 |
| `scripts/patch-assistant-ui-render-loop.mjs` | 根 `package.json` **postinstall** 里挂的 assistant-ui 渲染环补丁（上游 2026-11-06 重写 postinstall 时把这行删掉了，同步时必须挂回去）。⚠ pnpm 布局下补丁目标是 `apps/desktop/node_modules/@assistant-ui/core/...`（symlink → `.pnpm` store），**不在**根 `node_modules`；且必须先清空 npm 遗留树，否则脚本命中陈旧副本打印假 `already applied`（见 `20-pm-and-runtime.md` R14） |
| `scripts/patch-dingtalk-openapi-fallback.py` | **DingTalk 插件版缺「机器人 OpenAPI 主动发送」**（2026-12-05 第四十六轮同步后发现）：上游把 DingTalk 移出 core 后，`hermes-labs-plugins#dingtalk` 的 `send()` 在没有 `session_webhook` 时直接失败，而 **cron / home-channel 主动投递永远没有 session webhook**（默认 home 有 **11 个 job** `deliver=dingtalk:MW`）→ 投递全断。fork 的 `b03fc4483f5` 正是为这条路加的 OpenAPI 发送，随 core 文件一起被删。脚本幂等地把 `<home>/plugins/dingtalk/adapter.py` 补回（群走 `groupMessages/send`，DM 走 `oToMessages/batchSend` 并读 fork 的 contact cache `<home>/state/dingtalk_contacts.json` 取 `is_group`/`staff_id`），标记 `hermes-dingtalk-openapi-fallback`，原文件备份为 `adapter.py.pre-openapi-fallback`。**插件升级会覆盖 adapter.py → 升级后必须重跑**。验证：`cron run <job>` 后 `deliveries.db` 出现 `delivered` + `gateway.log` 有 `OpenAPI sampleMarkdown sent` |
| `plugins/web/kimi/{provider.py,__init__.py,plugin.yaml}` | Kimi（Moonshot）联网搜索 provider：`web.search_backend: kimi` / `web.extract_backend: kimi`；Basic `/v1/tools/search`（`web.kimi.search: basic`）+ Pro `/v1/tools/search_pro`（默认）+ `/v1/tools/fetch`；key 取 `MOONSHOT_API_KEY` → `KIMI_CN_API_KEY` → `KIMI_API_KEY`。测试 `tests/tools/test_web_providers_kimi.py`。**上游若新增同名 `plugins/web/kimi/` 会在同步时冲突** → 让路时把本站 provider 改名 `kimi-cn` 并同步改 8 个 home 的 `web.*_backend` |
| `tests/tui_gateway/test_quick_alias_mirror.py` | 「别名 quick command 必须在**实时会话**生效」的守卫（见下行）；6 用例。上游若重写 `slash.exec`/mirror 结构，这是唯一防线 |
| `tui_gateway/methods_slash.py`（**改上游文件**） | 私有补丁：`_quick_alias_target()` + `_mirror_model_switch()`，并在 `_mirror_slash_side_effects()` 里把 `quick_commands: type=alias` 解析成目标命令后**重放到实时会话**。原因：TUI/桌面/网页端先把未知命令送 `slash.exec` → 独立 `slash_worker` 子进程自己切模型（只改自己），客户端却打印"已切换" = 假成功。`_quick_alias_target` 里有一行 `# health: allow BLE001 -- …` 白名单，**同步时不可被删**（否则 `scripts/check` 红） |
| 8 个 home 的 `config.yaml` `quick_commands` | `/kimi` → `/model kimi-k3.1-pro --provider kimi-coding-cn`；`/ds` → `/model deepseek-flash --provider deepseek`（`type: alias`，`--global`/`--once` 可追加）。上游若改别名语义（CLI 重派发 / 网关 `_hm_expand_alias_quick_command` / TUI·桌面 `dispatch.type==='alias'`），这些命令会在对应 surface 失效 |

每轮同步后检查是否仍在、是否仍被引用：

```bash
for f in hermes_cli/cli_bridge_mixin.py scripts/patch-assistant-ui-render-loop.mjs; do
  [ -f "$f" ] && echo "ok $f" || echo "MISSING $f"; done
grep -n 'def _handle_bridge_command' hermes_cli/cli_bridge_mixin.py
# render-loop 补丁：pnpm 布局下目标在 desktop workspace（期望 1），根 node_modules 必须没有陈旧副本
grep -c 'hermes-render-loop-patch' apps/desktop/node_modules/@assistant-ui/core/dist/subscribable/subscribable.js
ls node_modules/@assistant-ui 2>/dev/null && echo '⚠ 根 node_modules 有陈旧 npm 副本，补丁会假阳性' || echo 'ok 根 node_modules 干净'
# /kimi 别名 → 实时会话重放（R4 新增）：期望 ('model','kimi-k3.1-pro --provider kimi-coding-cn') /
# ('model','deepseek-flash --provider deepseek')。必须带 PYTHONPATH=<repo> 与 3.14 PM 解释器（R13）
PYTHONPATH=<repo> <PM python> -c "from tui_gateway import server; s={'session_key':'k'}; print(server._quick_alias_target(s,'kimi',''), server._quick_alias_target(s,'ds',''))"
```

> **2026-10-17 起：`apps/desktop/electron/pool-eviction.ts` (+ `.test.ts`) 已退役。** 上游
> `c63d465dbc refactor(desktop): remove the dead local-backend pool subsystem`（2026-09-09）
> 之后，desktop 不再 spawn 每-profile 子进程（`entry.process` 恒为 null，改走
> `hermes gateway ensure` + `dialPoolBackend` + `BackendDialClaims`），池 cap / LRU / 准入判定
> 全部失去作用对象。fork 的「池饱和 backpressure」135 行随之退役，用户 2026-10-17 确认
> **不重建**。若将来又要恢复「每 profile 独立后端进程」，必须同时恢复 spawn 路径 + cap，
> 那时再连同 backpressure 一起重建。

## R5 · 逐行存活校验（不可省）

把"本地相对上次同步点的全部私有工作"逐行核对是否仍在合并后的树里：

```bash
# BASE = 上次同步到的上游 tip；REF = 本次合并前的 fork HEAD（即 39b2a067bd 一类）
BASE=<上次上游 tip> REF=<合并前 HEAD> ./venv/bin/python <verify_private.py>   # 期望末行 missing_total=0
```

脚本口径：取 `git diff $BASE..$REF -- <file>` 的 `+` 行（跳过 `DEVELOPMENT_LOG.md`、`.gitignore`），逐行确认仍存在于合并后的文件中。**刻意重写**的少数行放进 `EXPECTED_REWRITES` 白名单，白名单里每条都要能说出理由（例：把 source 启动从 `npm exec -- electron .` 换成 prepared Electron 运行时，因为上游换了实现）。

历史脚本模板：`/tmp/sync/verify_private.py`、`/tmp/sync2/…`、`/tmp/sync3/…`（临时目录可能被清；被清就按上述口径重建，脚本很短）。

## R6 · 常驻重叠文件（两侧都改，自动合并后必须人工复核）

- `gateway/run_turn.py` —— 我们放 bridge inbox + 对话镜像；上游放 turn / silence 判定链
- `hermes_cli/main_desktop.py` —— 我们放 `source` 启动的 `desktop.electron_flags`；上游反复重构启动实现
- `tests/hermes_cli/test_gui_command.py` —— 我们的 2 个 `electron_flags` 测试；上游反复重写该文件
- `agent/auxiliary_client.py`、`apps/desktop/electron/main.ts`、`apps/desktop/src/i18n/*.ts`
- `agent/reasoning_effort.py`（**2026-12-19 第五十轮新增**）—— 我们把 DeepSeek V4 词表对齐官方文档的三档：`DEEPSEEK_V4_EFFORTS = ("low","high","max")`、`DEEPSEEK_V4_OVERRIDES = {"medium":"high","xhigh":"high"}`（官方映射表：minimal→low、medium→high、xhigh→high、ultra→max；未设 effort 时服务端默认 high）。上游原值 = `("low","medium","high","max")` + `{"xhigh":"max"}`（medium 不发省不了 token，xhigh 被升到 max 贵一档）。`plugins/model-providers/opencode-zen/__init__.py` 的 `opencode-go` DeepSeek 分支共用同一常量；对应断言在 `tests/plugins/model_providers/test_deepseek_profile.py` 与 `test_opencode_go_profile.py`，快照 `tests/fixtures/provider_wire_snapshot_variants.json` 的 2 个 DeepSeek `xhigh` 单元随它变
- `tui_gateway/methods_slash.py` —— 我们把 `quick_commands: type=alias` 重放到实时会话（`_quick_alias_target` / `_mirror_model_switch`，且塞进 `_mirror_slash_side_effects` 的 `try` 内）；上游反复改 `_mirror_slash_side_effects` 的 mirror 表与忙时守卫
- ~~`plugins/platforms/dingtalk/adapter.py`~~ —— **已退役（2026-12-04 第四十六轮）**：上游 `69330b0988c` 把 DingTalk 移出 core（`plugins/platforms/dingtalk/**`、`hermes_cli/dingtalk_auth.py`、`Platform.DINGTALK`、`hermes_cli/platforms.py` 行、`hermes-dingtalk` toolset 全删），fork 的 +303/−33 入站媒体 delta（`_localize_media`：CDN URL 落盘、附件/图片大小上限、联系人缓存 `dingtalk_contacts.json`）随之退役 —— 保留 adapter 也无法注册（枚举与平台表都没了）。运行时零损失（8 个 home 无 dingtalk 启用）。若将来要回该能力，做法是改官方 Labs 插件 `hermes-labs-plugins#dingtalk`，不是恢复 core 文件

**零文本冲突 ≠ 零复核。** 每个重叠文件都要回答两件事：

1. **变量/符号作用域**：自动合并可能让调用点引用的名字被搬走 —— `py_compile` 查不出，必须 `grep` 确认定义在**使用之前**且同一作用域。实例：`gateway/run_turn.py` 里我们传 `bridge_user_msg=message_text`，必须确认 `message_text` 的赋值仍早于该调用点。
2. **判定前后语义**：我们该传"判定后的值"还是"判定前的值"。实例：bridge 镜像应显示 gateway **实际发出**的 `response`（silence 判定之后的值），否则 TUI 显示与实际发送不一致。

**第三条（2026-11-13 新增）：上游给私有 helper 改名会静默打断我们的代码。** `gateway/platforms/base.py` 的 `_read_httpx_body_with_limit` 被改成公开的 `read_httpx_body_with_limit`（slack/weixin 都跟进了），我们的 dingtalk `_localize_media` 仍 import 旧名 → **只有跑测试才暴露**（`ImportError`），`py_compile` 与 `typecheck` 都发现不了。同步后除了 grep 私有符号，还要 grep 我们私有代码里 **`from <上游模块> import _x` 形式的私有导入**：

```bash
# 我们私有 delta 里对上游私有符号的导入（最容易因上游改名而断）
git diff 90d6b98fd8 0cd738bcc1 --name-only | xargs grep -nE 'from (gateway|hermes_cli|agent|tools|tui_gateway)[a-z_.]* import _[a-z]' 2>/dev/null
```


## R7 · 其他既存红线

- `hermes_cli/main_install_repair.py`、`main_web_build.py` **本地已存在**（上游更早拆分），不要重复创建。
- 改 CLI 私有代码时改 `hermes_cli/cli_*_mixin.py`，**不要改 `cli.py`**（上游已把它拆成 mixin，只剩类头与少量未搬迁方法）。
- `bridge` 的落点与可达性探针（每轮同步后跑一次）：

  ```bash
  ./scripts/hermes-python -c "from cli import HermesCLI; print(HermesCLI._slash_handler('bridge'), len(HermesCLI._SLASH_DISPATCH))"
  # 期望：('_handle_bridge_command', True) 40
  #   命令数随上游增删（2026-12-04: egress/subscription/topup 删，mcp/backup 加；41→40）。
  #   判定标准只有前半段：bridge 走 `_handle_bridge_command` 的 fallback 解析（不在 _SLASH_DISPATCH 里）。
  #   ⚠ 不要用 `./venv/bin/python`（3.11，缺 mcp/_cffi_backend，见 `20-pm-and-runtime.md` R13）。
  ```

- 本地新增测试若用 `linux_only`/`macos_only`/`windows_only` 旧 marker，会被 CI 车道**静默忽略**（既不在任何 host 上跑，也不报错）；唯一 host-gating marker 是 `@pytest.mark.platforms(...)`。
- 不要"顺手"把上游删掉的读源码型测试加回来（上游在批量清洗那类测试，项目 `AGENTS.md` 明令禁止测试读源码）。

## R16 · 平台移出 core 与 left-core 自动迁移（2026-12-04 新增）

**上游从 2026-11-28 起把 5 个平台移出 core**（`880c95e7faf` weixin、`69330b0988c` dingtalk，另有 feishu/qqbot/wecom）：`plugins/platforms/<name>/**`、`Platform.<NAME>`、`hermes_cli/platforms.py` 行、`hermes-<name>` toolset bundle 全删，改为 catalog 插件（`plugin-catalog/<name>.yaml` → `NousResearch/hermes-official-plugins`（weixin/wecom/feishu/qqbot）或 `hermes-labs-plugins`（dingtalk））。

**同步后核心风险**：core 没有 adapter 了，若插件没装上 → 该平台静默断（journal 只报一句 `'weixin' is not a valid Platform`，路由条目被跳过）。

**自动迁移机制**（`hermes_cli/left_core_migration/`）：

| 环节 | 事实 |
|---|---|
| 触发 | `recover_at_startup()`，gateway/agent 启动时跑，**每进程每 home 一次**（`settings_fingerprint` 变了才重试，最多 3 轮） |
| 判据 | `feature_in_use(home)`：`platforms.<x>.enabled` + token/account，或 `.env` 的 `WEIXIN_TOKEN`+`WEIXIN_ACCOUNT_ID` / `DINGTALK_CLIENT_ID`+`SECRET` |
| consent | 非交互进程（gateway/桌面后端）= `security.allow_lazy_installs`（本机 8 个 home 均为 `true` → 自动装，不问） |
| **`default` 自 v1.1.x 起生效** | `plugin-catalog/weixin.yaml` / `qqbot.yaml` 是 `default: ">=0.24.0"`：v0.23.x 上不生效（走 left-core 迁移路径），**升到 v1.1.x 后判据满足**（`default` 判据同 `requires_hermes`，`running_hermes_version()` 取 `version_info.base_version`）→ `default-plugins.settled` 的 `defaults` 不再是 `[]`（2026-12-26 实测 `["google","hermes-mobile-app-connector","qqbot","weixin"]`，identity=合并 commit）。四个都已在 `~/.hermes/plugins/`，无需额外安装 |
| 耗时 | clone 官方仓库 + 用 PM worker 装插件 Python 依赖（dingtalk 要 `dingtalk-stream`/`alibabacloud-dingtalk`/`qrcode`/`websockets`），**首次可达数分钟**；`~/.hermes/cache/left-core.installing-<name>` 是进行中标记 |
| 记录 | `~/.hermes/plugins/.install-metadata.json`（catalog pin/repo/tier）+ `~/.hermes/cache/default-plugins.settled`（`defaults: []` = default 集合为空，符合 v0.23.x） |

**同步后的验证清单**（缺一不可）：

```bash
ls ~/.hermes/plugins/                                  # 期望出现 weixin（+ 各 profile 实际用到的平台）
cat ~/.hermes/plugins/.install-metadata.json           # 期望有 "weixin": {catalog: {repo: hermes-official-plugins, ...}}
journalctl --user -u hermes-gateway --since '10 min ago' | grep -c "is not a valid Platform"   # 迁移完成后应为 0
# ⚠ cron 的 delivery target 也是实打实的依赖（2026-12-05 实测：默认 home 11 个 job 全 deliver=dingtalk:MW）
python3 -c "import json;d=json.load(open('$HOME/.hermes/cron/jobs.json'));j=d if isinstance(d,list) else d.get('jobs',d);j=list(j.values()) if isinstance(j,dict) else j;[print(x.get('id'),x.get('deliver')) for x in j if any(k in str(x.get('deliver','')).lower() for k in ('dingtalk','feishu','weixin','wecom','qqbot'))]"
sqlite3 ~/.hermes/cron/deliveries.db "select substr(created_at,1,19),status,substr(coalesce(error,''),1,80) from deliveries order by created_at desc limit 5;"
```

失败/没装时手工补：`hermes plugins install <name>`（`_install_command()` 的同一命令）。**然后实际收发一条消息验证**（`'<name>' is not a valid Platform` 消失 ≠ 登录态还在）。

**投递特有的失败形态**：`live adapter send failed: No valid session_webhook available. Reply must follow an incoming message.` = 该平台的 catalog 插件**不支持主动推送**（钉钉就是这样，见 R4 的 `scripts/patch-dingtalk-openapi-fallback.py`）；`Unknown or unregistered plugin platform: X … which is installed but off: run hermes plugins enable X` = 插件装了但没进 `plugins.enabled`。**job 执行 `completed` ≠ 投递成功** —— 投递结果只在 `deliveries.db`。
