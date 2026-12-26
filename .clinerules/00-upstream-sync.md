# 本 fork 的操作规则 · 上游同步

适用范围：本仓库是 `Morrowind-Xie/hermes-agent` 的 fork。`AGENTS.md` 管**项目源码怎么写**（上游规范，含各区域 `AGENTS.md`）；本目录管**如何操作这个 fork**（同步、验证、运行）。冲突时取更严者。

远端：`origin` = `NousResearch/hermes-agent`（上游）；`fork` = `Morrowind-Xie/hermes-agent`（我们的推送目标）。

---

## R1 · 同步触发策略（最重要）

**上游更新极快（单日 288 ~ 3194 个提交）。用户不打算随时跟进，默认姿态是"不同步"。**

- **只在出现「新的稳定 tag 且尚未并入 HEAD」时，才主动提示同步。** 其余任何时刻都不要劝同步。
- 用户主动问「检查上游情况」时，**照常报告全部事实**（behind/ahead、上游 tip、规模、热点目录、冲突预演、是否需要装/重装 JS 依赖、`uv sync`、web 重建）—— 这只是报告，不是提示同步。结论行必须明确写「无需同步（最新稳定 tag 已并入）」或「有新的稳定 tag，建议同步」。
- 只有用户明确说「同步」才动手。

判定命令（已实测，直接照抄）：

```bash
git fetch origin --tags --prune -q
# 两套 tag 体系并存：旧日期式 v20YY.M.D（2026-09-24 的 v2026.9.24 之后停用）
# 与现行语义化 v0.MINOR.PATCH（v0.21.x → v0.23.0 …）。取 creatordate 最新者。
tag=$(git tag --sort=-creatordate | grep -E '^(v20[0-9]{2}\.[0-9]+\.[0-9]+|v[0-9]+\.[0-9]+\.[0-9]+)$' | head -1)
git merge-base --is-ancestor "$tag" HEAD && echo "SYNCED  $tag" || echo "NEW STABLE TAG  $tag"
```

- **稳定 tag** = `^v20[0-9]{2}\.[0-9]+\.[0-9]+$`（旧日期式，如 `v2026.9.24`，已停用）**或** `^v[0-9]+\.[0-9]+\.[0-9]+$`（现行语义化：`v0.21.x`…`v0.23.6`，2026-12-08 起切到 `v1.0.x`，最新 `v1.0.7`）。
  ⚠ **2026-12-19 实测再次假阴性**：只匹配 `v0.*` 得到 `SYNCED v0.23.6`，实际已有 8 个未并入的稳定 tag `v1.0.0`…`v1.0.7` → 正则已改为 `v[0-9]+\.[0-9]+\.[0-9]+`。
  ⚠ **只用日期式正则会假阴性（漏报）**：2026-10-31 那次实测，只查日期式得到 `SYNCED v2026.9.24`，而实际上游已跨过 `v0.22.6` / `v0.22.7` / `v0.23.0` 三个稳定版。
- **不算稳定版，必须忽略**：`rc.N-v0.21.5`、`abandoned-rc.N-v0.21.5`、`v0.21.4+canary.<ts>` —— 这些是发布流水线的试切/废弃候选，一天能出十几个（实测 09-26 一天出了 6 个 rc + 6 个 abandoned）。
- `SYNCED` = 最新稳定 tag 已是 HEAD 祖先 → **不提示同步**；`NEW STABLE TAG` = 未并入 → 提示，并附规模 / 冲突预演 / 依赖影响（是否需装 JS 依赖、`uv sync`、重建 web）。
- 一次 fetch 出现多个新稳定 tag 时，只报最新那个，并说明跨越了哪几个。
- **另一条同样会假阴性的捷径**：`git describe --tags HEAD` 在语义化体系下给出 `v0.22.5+canary.…-197-g…`，只能说明「HEAD 含 v0.22.5」，**不能**证明「最新稳定 tag 已并入」。


## R2 · 同步执行流程（用户说「同步」后照此执行）

1. **预检**：工作区干净、`main == fork/main`；记下 gateway / dashboard / desktop 的 PID（同步后要重启，见 `20-pm-and-runtime.md`）。
2. **冲突预演**：`git merge-tree --write-tree --name-only main origin/main`（历史准确率 100%，与实跑逐字一致）。
3. **合并**：`git merge origin/main --no-edit`，逐文件解冲突（原则见 `10-fork-private-deltas.md`）。
4. **逐行存活校验**（R5，不可省）：确认本地私有改动没被静默丢弃。
5. **语义复核**：按 `10-fork-private-deltas.md` 的重叠文件清单逐个查（**零文本冲突 ≠ 零复核**）。
6. **全串行验证链**：pytest → `uv lock --check` →（如需要）`pnpm install --frozen-lockfile`（**必须前置 `PATH=$HOME/.hermes/tools/node-26.15.1-linux-x64/bin:$HOME/.hermes/tools/pnpm-12.15.0-linux-x64/bin:$PATH`，见 `20-pm-and-runtime.md` R14**；lockfile 体系变化时还要先清空旧 `node_modules`）→ `typecheck` → **`lint`（oxlint，2026-12 起替代 eslint）** → 定向 vitest →（如需要）web build → desktop build。
   ⚠ 长任务（pytest / build）一律按 `20-pm-and-runtime.md` R15 放后台（`setsid nohup … > log 2>&1 &`）+ 日志轮询，**不要在 Cline 终端前台跑** —— `run_tests.sh:243` 的 `exec` 会把终端 shell 换成测试解释器，其后所有 `run_commands` 丢回执。
7. **写日志 + 推送**：`DEVELOPMENT_LOG.md` 顶部新增条目，然后 `git push fork main`。

## R3 · 验证节奏与不可跳过的项

- **全串行**：禁止同时压 pytest + vitest + tsc + build（并发会产生假阳性）。
- **`typecheck` 不可跳**：上游会成批删除"它自己树里没人引用"的模块（实测删过 `pool-eviction.ts`、`gitlock.ts`、`deep-link-route.ts`、`update-remote.ts`），这类丢失**只有 typecheck/import 能发现**。
- **`oxlint` 不可跳**（2026-12 起上游用 oxlint + tsrs 全面替换 eslint：`package.json` devDeps 里 eslint/@eslint/js/typescript-eslint/eslint-plugin-react-hooks/globals 全部删除，换成 `oxlint 1.94.0` + `oxlint-tsgolint` + `tsrs`；`justfile` 的 `eslint` recipe 改 `oxlint`，`lefthook.yml` 5 处 `just eslint` → `just oxlint`）。它比 eslint 更严：**diff-scoped ratchet 会因新增 warning 直接 exit 1**，且自动合并打乱 import 顺序时 `tsc`/vitest 都不报。命令：
  ```bash
  cd apps/desktop && pnpm --filter hermes run lint      # = node ../../scripts/ci/oxlint-check.mjs src/ electron/ e2e/
  ```
  ⚠ **merge commit 里直接跑会假红**：ratchet 默认 base = `HEAD^1`，而我们刚从上游合入数千提交 → 上游原有的 warning 全被算成"我们引入的"（实测 2026-12-04 报 241 new warnings / **0 error**，全部来自上游 `document` 与 `no-floating-promises`）。判定我们自己的代码是否干净，要用 merge 前的上游 tip 作 base：
  ```bash
  cd apps/desktop && node ../../scripts/ci/oxlint-check.mjs --base <merge 前的 origin/main tip> src/ electron/ e2e/
  # 期望：oxlint: 0 error(s), 0 new warning(s) in diff (<base>)
  ```
  同理，若本波改动了 `web/` 或 `ui-tui/`，也跑一次对应 workspace 的 lint（`pnpm --filter web run lint`；根 `pnpm run check` 含 typecheck+test+lint，较重，按需）。
- 冲突标记必须清零：`git grep -c '^<<<<<<< ' | wc -l` → `0`。
- 判"要不要装/重装 JS 依赖 / 要不要重建 web" **看 `git diff --stat` 与 lockfile 实际差异，不要看版本号** —— 上游主线版本恒为 `0.0.0`（真实身份 = release tag + `install-stamp.json`）。
- 定向 pytest：跑 `10-fork-private-deltas.md` 的常规集，**再加**本波改动热点目录对应的测试文件（上游新增的测试文件按文件名直接加）。
