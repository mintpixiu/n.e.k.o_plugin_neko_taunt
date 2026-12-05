# 发布到 N.E.K.O 插件市场（neko_taunt）

> 状态：**已上架**。市场插件 id `158`，stable 最新版本 `1.0.2`，
> `verification_status: passed`。
> 市场页面：https://market.project-neko.cn/#/plugin/158

---

## 1. 最终状态

| 项 | 值 |
|---|---|
| Market 插件 | id `158` / slug `neko_taunt` / status `approved` |
| 市场页面 | https://market.project-neko.cn/#/plugin/158 |
| stable 最新版 | `1.0.2`（`is_latest=true`） |
| 市场验证 | `passed` — 标准 GitHub Actions 发布证据已通过校验 |
| 首次审核 submission | `219`，`approved`（2026-11-14T10:35:09Z） |
| GitHub 仓库 | https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt |
| 当前 Release | https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.0.2 |
| Release commit | `8a68b2a312b6ff85a5facc88f69cb46ddc07b7de` |
| Release CI | https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/actions/runs/43591853831 |
| 包大小 | 68,600 bytes |
| 包 sha256 | `b455ad02426c198d2a8019c3dec45c8b2b6408fb24a672c60202560774dece71` |
| payload hash | `c1c81a0c247e051141c1e4a0819619a9a6d3078a9cd3a5881a4b3de225006a6d` |

本机已验证：Release 包 sha256 与市场登记一致；包内运行时代码与真机启动版本逐字节一致。

---

## 2. 1.0.2 的「配合主动搭话」

这是本轮新增的核心能力：

- `follow_host_proactive = true`（默认）：自动嘲讽只在 N.E.K.O 自己的「主动搭话」开关打开时运行；
- `auto_taunt_interval_minutes = 0`（默认）：跟随宿主 `proactiveChatInterval`，最低 5 分钟，
  不会比宿主更频繁；
- 宿主主服务不可达时自动模式安静跳过，不会乱猜、不会偷偷退回独立计时；
- 新增 `taunt_proactive` 入口：宿主主动搭话关闭时只返回 `sent=false`，不推送；
- 新增 `host_proactive.py`：只对 `http://127.0.0.1:48911/api/proactive/mode` 做只读 GET，
  代码拒绝任何非 loopback 地址；30 秒缓存，不影响宿主；
- `taunt_status` 会显示宿主主动搭话是否可用、是否开启、宿主间隔和实际生效间隔。

用户明确说「现在就骂我」时仍用 `taunt_speak` / `taunt_now`，不受宿主主动搭话开关限制。

---

## 3. 验证证据

### 3.1 插件内测试与 lint

```text
python -m pytest -q                         40 passed
ruff 0.12.4（CI 参数）                      All checks passed
```

覆盖：146 句台词数据、选择器、四语情境推断、跨午夜免打扰、提示契约、
宿主主动搭话 URL 校验/解析/缓存、清单/i18n/schema/入口 async、无外部网络 import。

### 3.2 官方发布检查

```text
neko-plugin check -r --market-release <neko_taunt>
  passed
  version=1.0.2
  payload_hash_verified=True
  tests=passed
```

GitHub Actions：

| 工作流 | 结果 |
|---|---|
| Verify（tag `v1.0.2`） | success |
| Release（tag `v1.0.2`） | success（含 build provenance attestation） |

### 3.3 真机宿主验证（Windows，Steam 版 N.E.K.O）

```text
导入/启动                                    success
日志                                         ready: 146 lines, default=ja, auto=False
入口列表                                     7 个插件入口 + 1 个 LLM 工具
taunt_status                                 host_proactive.available=true, enabled=true, interval=120, mode=custom
taunt_mode(true, 0)                          持久化成功；effective_auto_interval_seconds=300
taunt_proactive                               sent=true，宿主开启时推送成功
taunt_mode(false, 0)                         恢复默认，自动关闭
插件错误日志                                  空
```

> 没有改动宿主的主动搭话设置；测试只读取了它。真实对话里让猫娘逐个角色开口
> 仍未逐条验证，这一点不冒充已验证。

---

## 4. 发布过程中踩到的两个平台细节

这两个都不是插件逻辑问题，但会影响发版：

1. **reusable workflow 权限升级**
   当前上游 `plugin-market-release.yml@main` 的 `attest` job 请求
   `contents: write` + `id-token: write` + `attestations: write`。
   调用方只给 `contents: write` 时，GitHub 在启动阶段直接 `startup_failure`。
   修法：`release.yml` 顶层同时授予三项权限。

2. **Market 要求标准工作流的 attestation**
   早期用 pin 到旧 commit 的 release workflow 能生成包，但 Market 返回
   `release_publish_failed: market-evidence.json 未绑定标准 N.E.K.O release workflow`。
   切回 `@main` + 上面的权限后，Release CI 的 `attest-build-provenance` 成功，
   Market 接受并返回 HTTP 201。

---

## 5. 版本历史

| 版本 | 内容 | 市场 |
|---|---|---|
| `1.0.0` | 146 句四语台词、6 入口、可选自动嘲讽 | 审核通过的基础版本，未发布 Market stable |
| `1.0.1` | 新增主动搭话跟随/`taunt_proactive` | GitHub Release；Market 以非标准 workflow 证据拒绝 |
| `1.0.2` | 标准 workflow + attestation，运行时代码同 1.0.1 | **Market stable，当前最新** |
| `1.1.0` | 新增「杂鱼等级」控制面板（`[[plugin.ui.panel]]` + `ui/panel.tsx` + `taunt_set_intensity`），台词库与自动嘲讽逻辑不变 | 未发布（仅本地提交，待审） |
| `1.2.0` | 台词库扩到 **318 句 / 12 种语言**（新增繁中、西、法、德、俄、泰、越、印尼），强度扩到 **1–5 档**，面板与配置同步 | 未发布（本地/远端 main，待审） |
| `1.3.0` | 日语扩到 **127 句**，7 分类 × 5 档每格 ≥3 句（全库 361 句）；只加台词，逻辑不变 | 未发布（本地/远端 main，待审） |
| `1.4.0` | 主动嘲讽默认改为 **join**（`ai_behavior="read"`）：台词融进 N.E.K.O 自己那轮主动搭话，不再另起一轮；新增 `proactive_delivery` 配置 | 未发布（本地/远端 main，待审） |
| `1.5.0` | 控制面板增加**嘲讽语言**下拉（12 种语言 + 混合语言）；新增 `taunt_set_language` 入口/动作，写入 `default_language` | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.5.0>（tag 指向 `fb96a55`；资产 `neko_taunt.neko-plugin` 99,781 bytes / sha256 `1b921d32…`、`neko_taunt.market-release-check.txt`、`market-evidence.json`；未上 Market） |
| `1.5.1` | 文档补丁：README 刷新（Release 安装、更新日志、目录树、验证说明）+ 发布证据记录；**运行时代码与 1.5.0 相同** | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.5.1>（资产见 Release 页面；未上 Market） |
| `1.6.0` | **修复语言选错**：选韩语却输出日语（回退阶梯会跨语言，已锁死在该语言）；**混合语言改为真正的多语言输出**（一次两条、两种语言）；提示词加硬性语言要求；新增 12 语言 × 7 分类 × 5 档的回归测试 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.6.0>（资产见 Release 页面；未上 Market） |
| `1.6.1` | 混合语言改为**均匀随机**：12 种语言等概率、顺序随机，不再固定日语打头；面板的混合预览按等级轮换语言 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.6.1>（资产见 Release 页面；未上 Market） |
| `1.7.0` | 新增**每次说几句**（1–5）：面板数字输入 + `taunt_set_count` 入口，`taunt_count` 配置；指定语言重复该语言、mix 每句一种语言；**主动搭话与自动嘲讽按同一数量输出** | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.7.0>（资产见 Release 页面；未上 Market） |
| `1.7.1` | 提示词加硬约束（第一句直接用所选语言，禁止日语/中文开场）；`taunt_status` 新增 `last_delivery` 诊断字段 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.7.1>（资产见 Release 页面；未上 Market） |
| `1.7.2` | 强度控件从「按钮 + 进度条」改为**可拖拽滑条**（400ms 防抖提交），面板更直观 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.7.2>（资产见 Release 页面；未上 Market） |
| `1.7.3` | 恢复 1–5 档按钮，并新增**可拖拽百分比进度条**（0–100%，与档位联动、400ms 防抖） | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.7.3>（资产见 Release 页面；未上 Market） |
| `1.7.4` | 修拖动顿感：进度条只保留 5 个固定档位（百分比仅显示），单一本地状态 + 350ms 提交，服务端刷新不再回拽滑块 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.7.4>（资产见 Release 页面；未上 Market） |
| `1.7.5` | 进度条改为**连续拖动**（来回丝滑、不跳格），松手按最近固定档位生效；档位按钮仍精确选档 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.7.5>（资产见 Release 页面；未上 Market） |
| `1.7.6` | 百分比改为 **0–100%**（1→0%、5→100%），拖动时数字连续变化；档位固定 1–5 不变 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.7.6>（资产见 Release 页面；未上 Market） |
| `1.7.7` | 按 ChatGPT 思考档位 UI 重排（顶部胶囊 + 百分比、滑条 + 刻度、档位按钮），跨刻度吸附到固定档位 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.7.7>（资产见 Release 页面；未上 Market） |
| `1.8.0` | 「每次说几句」加**开关**（`multi_line` / `taunt_set_multi`），句数上限 **1–30**；关闭时永远一句，开启后混合语言超过 12 句自动循环 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.8.0>（资产见 Release 页面；未上 Market） |
| `1.8.1` | 开关改为乐观切换（点击立即开/关 + 徽标「已开启/已关闭」），不再依赖 props.actions 是否就绪；失败才回弹 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.8.1>（资产见 Release 页面；未上 Market） |
| `1.9.0` | 档位改为 AI 思考档位式双控件（5 档位 + 0–100% 输出强度），强度写入提示词，拉满时徽标循环闪动 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.9.0>（资产见 Release 页面；未上 Market） |
| `1.10.0` | 拉满 = ⚡ 双倍输出（句数 ×2）；每次句数上限放开到 1–1000（随便填，台词库用完循环） | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.10.0>（资产见 Release 页面；未上 Market） |
| `1.11.0` | 双倍输出改为**独立开关**（`double_output` / `taunt_set_double`），开=句数 ×2 + 提示词双倍力度，关=正常数量 | **GitHub Release 已发布**：<https://github.com/mintpixiu/n.e.k.o_plugin_neko_taunt/releases/tag/v1.11.0>（资产见 Release 页面；未上 Market） |

版本号纪律：已发布过的版本号不复用；改代码必须升版本。

---

## 6. 本机发布环境备注（不影响 CI/Market）

这台 Windows 机器上 DSH 子进程无法写 `%LOCALAPPDATA%`，因此发布时临时用了：

1. `%LOCALAPPDATA%\neko-plugin\sync-locks` → 工作区目录的 junction；
2. `tools/uvx_shim.py` + `.bin\uvx.exe` 把 `uvx ruff==0.12.4` 路由到本地 ruff；
3. `SSL_CERT_FILE` 指向 certifi + Windows 根证书合并的 PEM；
4. `UV_CACHE_DIR` / `UV_TOOL_DIR` 指向工作区。

GitHub Actions 和 Market 使用标准环境，不依赖这些本机措施。
不要把这些临时目录提交进插件仓库。</content>