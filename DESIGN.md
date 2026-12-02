# DESIGN — 猫娘嘲讽·杂鱼

## 1. 问题

让对话模型「自由发挥骂人」有三个问题：

1. **不稳定**：同一句「骂我」可能得到安慰、说教、或者一段完全跑偏的发挥。
2. **越界**：模型容易滑向真正的人身攻击、外貌羞辱或性暗示，市场审核和用户体验都不可接受。
3. **多语言质量不可控**：日语雌小鬼的语感（拖长音、♡、自称、终助词）很难要求模型每次现编。

所以这个插件把「说什么」和「怎么说」拆开：

- 插件负责**选一句手写的、可审计的台词**，并给出中文释义、罗马音和语气提示。
- 宿主里的猫娘负责**用自己的声音说出来**，保留称呼、停顿和角色感。
- 提示里固定带边界规则；用户说停就停。

## 2. 非目标

- 不调用任何模型 API（没有密钥、没有外部网络）。
- 唯一的 HTTP 请求是只读 `GET http://127.0.0.1:48911/api/proactive/mode`，
  用于读取宿主自己的「主动搭话」开关；代码拒绝非 loopback 地址。
- 不读聊天历史、屏幕、剪贴板、文件。
- 不修改宿主的人设 / system prompt。
- 不生成新的辱骂词；台词库是固定集合。
- 不做「越骂越狠」的升级机制；强度只是选词档位。

## 3. 模块

```text
┌─────────────────────────────────────────────────────────────┐
│ N.E.K.O Host                                                │
│  ┌───────────────────────┐      ┌────────────────────────┐  │
│  │ Dialogue LLM          │      │ Plugin Center           │  │
│  │  @llm_tool neko_taunt │      │ entries / UI actions    │  │
│  └───────────┬───────────┘      └───────────┬────────────┘  │
│              │ tool call                    │ trigger        │
│              ▼                              ▼                │
│  ┌───────────────────────────────────────────────────────┐  │
│  │ Plugin process: NekoTauntPlugin                       │  │
│  │  ├─ taunt_now / taunt_preview / taunt_library         │  │
│  │  ├─ taunt_speak  ── push_message(ai_behavior=respond) │  │
│  │  ├─ taunt_proactive ── 先读宿主主动搭话开关            │  │
│  │  ├─ taunt_status / taunt_mode                         │  │
│  │  ├─ taunt_set_intensity ── 1/2/3 档强度（面板按钮）    │  │
│  │  ├─ ui/panel.tsx + @ui.context("taunt_panel")         │  │
│  │  ├─ auto_taunt_tick (opt-in timer)                    │  │
│  │  ├─ host_proactive.py: loopback GET /api/proactive/mode│  │
│  │  └─ lines.py: 361 lines + TauntSelector               │  │
│  └───────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────┘
```

| 文件 | 职责 |
|---|---|
| `lines.py` | 纯数据 + 纯逻辑：台词、分类、语言权重、情境推断、免打扰、提示渲染。无 SDK 依赖，可在 Linux CI 直接 import。 |
| `ui/panel.tsx` | Hosted UI 控制面板「杂鱼等级」：1/2/3 档切换 + 该档示例台词预览。只渲染 `props.state`、只调用一个 action。 |
| `host_proactive.py` | 只读宿主主动搭话开关：loopback URL 校验、响应解析、30 秒缓存。 |
| `__init__.py` | SDK facade：生命周期、配置、LLM 工具、八个入口、控制面板 context、可选的定时器与 `push_message`。 |
| `plugin.toml` | 身份、SDK 约束、`[taunt]` 默认配置。 |
| `config.schema.json` | 配置面板字段与四语说明。 |
| `i18n/` | 插件名 / 描述 / 按钮的 zh-CN、en、ja、ko。 |

## 4. 数据模型

```python
@dataclass(frozen=True)
class TauntLine:
    id: str          # ja-zako-01，发布后不变
    lang: str        # ja | zh | en | ko
    category: str    # zako | clumsy | slow | lose | idle | clingy | praise
    intensity: int   # 1 | 2 | 3
    text: str        # 目标语言原句
    romaji: str      # 仅日语，帮助模型读准
    meaning: str     # 中文释义，帮助模型理解而不是猜
    tone: str        # 中文语气提示
```

- **id 稳定**：便于诊断、去重、测试；已发布版本不改旧 id。
- **`meaning` 是安全阀**：模型知道「ざぁこ」= 杂鱼，不会误判成严重侮辱而拒绝或过度道歉。
- **无持久化**：台词库随包发布；运行期只在内存里存 recent ids 和自动计数。

### 规模

| 语言 | 句数 |
|---|---|
| 日语 | 127 |
| 中文 | 45 |
| 英语 | 38 |
| 韩语 | 39 |
| 繁中 | 14 |
| 西班牙语 | 14 |
| 法语 | 14 |
| 德语 | 14 |
| 俄语 | 14 |
| 泰语 | 14 |
| 越南语 | 14 |
| 印尼语 | 14 |
| **合计** | **361** |

日语是**绝对主力**：7 个分类 × 5 个档位**每格至少 3 句**（共 35 格，无空格），
占全库约 35%。`mix` 取两条不同语言的台词，日语只是候选之一。
其余 11 种语言也都覆盖 7 个分类和 1–5 全部档位。

## 5. 选择算法

`TauntSelector.select(language, category, intensity, situation)`：

1. **语言**
   - `auto` → 配置 `default_language`（默认 `ja`）。
   - `mix` → 见下方「混合模式」：一次取两条不同语言的台词。
   - 未知值 → 默认语言。
   - **回退只在同一种语言内进行**（同分类 → 任意强度 → 任意分类 → 该语言全部）；
     只有该语言一条台词都没有时才会掉到别的语言。选韩语却说出日语，就是回退阶梯
     之前会跨语言导致的，1.6.0 已修。

2. **混合模式（mix）**：`select_mixed(count)` 先把 12 种语言**均匀打乱**，再各取一条
   （语言互不相同，顺序即打乱后的顺序）。因此第一次输出不一定是日语，任何语言打头的
   概率相同；1.6.0 之前按 `_MIX_WEIGHTS` 抽，日语 0.35 权重导致几乎总是日语打头。
   `delivery_prompt` 把它们排成「1. 韩语：「…」 2. 西班牙语：「…」」，并明确要求
   「每种语言用自己的写法，不要统一翻译」。

3. **每次句数（count）**：`taunt_count`（1–5，面板可填）决定一次交付几句。
   `select_bundle()` 在指定语言时重复抽该语言的不同句子；`mix` 时交给 `select_mixed`，
   每句一种语言。主动搭话与自动嘲讽都走同一个 `_pick_bundle`，所以数量一致。
   传 `count` 参数可单次覆盖配置。

4. **分类**
   - 指定分类直接用。
   - `auto` → 先按 `situation` 关键词推断（12 种语言都覆盖）；仍推断不出就按权重抽：
     `zako .26 / idle .18 / clumsy .14 / slow .12 / lose .12 / clingy .09 / praise .09`。

5. **强度**
   - 只从 `intensity <= 请求值` 的池子里选。请求 2 时不会冒出 3 级台词。
   - 配置默认值在未传 `intensity` 时使用。

6. **回退阶梯**（保证永远不抛异常，且不离开所选语言）
   - 同语言 + 同分类 + 强度内；
   - 同语言 + 同分类（任意强度）；
   - 同语言 + 任意分类 + 强度内；
   - 同语言任意台词；
   - 以上都为空（该语言无数据）时才用同分类 / 全部台词兜底。

7. **不重复**
   - `deque(maxlen=12)` 记住最近 id，优先选不在 recent 的。
   - 池子全被 recent 覆盖时清空约束，避免死循环。
   - 线程安全：`threading.Lock` 保护 deque，entry 与 timer 可并发。

## 6. 交付路径

### 6.1 对话期：`@llm_tool(name="neko_taunt")`

返回：

```json
{
  "line_id": "ja-zako-01",
  "language": "ja",
  "language_name": "日语",
  "category": "zako",
  "intensity": 1,
  "text": "ふふっ、ざぁこ♡ ざぁこ♡",
  "romaji": "fufu, zaa-ko♡ zaa-ko♡",
  "translation_zh": "呵呵，杂鱼♡ 杂鱼♡",
  "tone": "轻飘飘地拖长音",
  "summary": "请用日语说：『…』。只输出这一句…",
  "instruction": "现在是猫娘嘲讽时间。…规则：只许玩闹式嘲讽…"
}
```

模型看到 `summary` / `line` / `instruction`，直接在当前回合说出来。

### 6.2 Agent 入口：`taunt_now`

同样的素材，但作为 `@plugin_entry` 返回。用于宿主 Agent 路由（用户说「骂我」时由宿主选插件），
不主动推送，避免与 Agent 自己的回复重复。

### 6.3 主动推送：`taunt_speak` / `taunt_proactive` / 自动模式

`push_message(visibility=[], ai_behavior=..., parts=[text])`：

- `visibility=[]`：用户看不到插件原文，只看到猫娘生成的那一句。
- `ai_behavior` 由 `proactive_delivery` 决定：
  - `join`（默认）→ `"read"`：台词进上下文但不打断、不起新回合。N.E.K.O 自己那轮
    主动搭话开口时，猫娘顺手把它说出来——这是「配合宿主主动搭话」的主路径。
  - `separate` → `"respond"`：宿主立即起一轮，插件自己说话。
  - `taunt_speak` 永远用 `"respond"`（用户明确要求「现在就骂」）。
- 文本里带 `{MASTER_NAME}` 占位符，由宿主按 session 展开（插件不知道消息会落到哪个角色）。
- `target_lanlan` 从入口 `_ctx` 取，保证多角色时路由正确。

`taunt_proactive` 在推送前先读宿主的「主动搭话」开关：关闭或不可用时只返回
`sent=false`，不推送，避免和宿主自己的主动搭话策略打架。自动模式同样使用
这个开关（见第 7 节）。

为什么不总是 `respond`：宿主已经在自己的节奏里主动搭话，插件再 `respond` 就会
多出一轮「主动消息」。`read` 把「说什么」交给插件、把「什么时候开口」留给宿主，
职责边界和整个设计一致。

### 6.4 预览 / 语录库 / 状态

纯读取，不推送。`metadata.result_kind="event"`，避免宿主把查询回执当成「任务完成汇报」。

### 6.5 控制面板：杂鱼等级 + 语言（Hosted UI）

`[[plugin.ui.panel]]` 声明一个 `ui/panel.tsx` 面板（`context = "taunt_panel"`，
权限只有 `state:read` + `action:call`）。它解决两件事：**选 1–5 档强度**、**选嘲讽语言**
（12 种语言 + 混合语言）。

- `@ui.context(id="taunt_panel")` 提供 `props.state`：
  `intensity` / `min_intensity` / `max_intensity` / `intensity_name` /
  `default_language` / `languages`（14 个选项的 code/name/native）/
  `language` / `language_name` / `language_native` /
  `sample`（首句）/ `samples`（同档候选）/ `library_total` / `by_language` / `auto_taunt`。
  预览语言跟着 `default_language` 走（`auto` / `mix` 按日语预览）。
- `@ui.action(id="taunt_set_intensity")` 挂在同名 `@plugin_entry` 上，
  入口把 `default_intensity` 收敛到 1–5、写内存、尝试 `config.update`，
  返回 `intensity / previous_intensity / persisted / sample`；持久化失败仍然生效，
  只是 `persisted=false`（与 `taunt_mode` 同一套约定）。
- `@ui.action(id="taunt_set_language")` 同样挂在同名入口上：把输入经
  `normalize_language()` 收敛成 12 个代码或 `mix`，写 `default_language` 并持久化，
  返回 `language / previous_language / persisted / sample`。单次请求仍可临时指定语言，
  这个入口只改默认值。
- 预览用 `lines.sample_lines()` 而不是 `TauntSelector.select()`：
  面板只是「看」，不该消耗对话选择器的去重历史，也不该让面板拖慢真正的嘲讽。
- 面板文案走 `props.t("panel.*")`，四语都在 `i18n/<locale>.json`；
  等级名与含义在面板里翻译，Python 不掺 locale 字符串。

`ui/panel.tsx` 受宿主约束：只能 `import` `@neko/plugin-ui`，必须是 `export default function`，
没有 `localStorage` / `window.confirm` / 动态 `import()`，且必须写完整的 `props.api.call(...)`
（裸 `api.` 会被宿主检查器拒绝）。

## 7. 自动模式状态机

```text
startup: auto_taunt=false, last=now, count=0
   │
   ├─ user taunt_mode(true) / 配置开启
   ▼
tick every 60s:
   ├─ disabled            → skip
   ├─ quiet_hours         → skip
   ├─ follow_host_proactive?
   │    ├─ probe loopback /api/proactive/mode
   │    ├─ unavailable    → skip host_unavailable
   │    └─ disabled       → skip host_proactive_off
   ├─ count >= max        → skip
   ├─ now-last < interval → skip
   │    (interval = configured minutes, or host interval when configured 0)
   ├─ reserve slot (last=now)
   ├─ select line (category=auto_taunt_category)
   ├─ push_message
   │    ├─ submitted → count += 1
   │    └─ rejected  → last=0（下个 tick 可重试）
   └─ end
   │
   ├─ user taunt_mode(false) → stop immediately, count=0
   └─ shutdown → timer stops with process
```

设计取舍：

- 定时器固定 60 秒 tick；配置 0 时跟随宿主 `proactiveChatInterval`，最低 5 分钟，避免频繁起 LLM 轮次。
- `follow_host_proactive=true` 时，宿主主动搭话关闭/不可用是**硬门**：自动模式不推送，也不会偷偷退回独立计时。
- 上限是「每次插件会话」，不持久化；重启后重新计数。
- 免打扰用本地时钟；支持 `23:00-08:00` 跨午夜。
- 推送失败不增加计数，但把 `last` 置 0，下一次 tick 可重试；不会在同一 tick 内循环重试。

## 8. 配置与错误处理

- `config.dump()` 读取 `[taunt]`；`normalize_config()` 对每个字段做类型/范围/枚举收敛，坏值回默认。
- `taunt_mode` 先改内存，再 `config.update({"taunt": 当前完整表})`；持久化失败仍生效，返回 `persisted=false`。
- LLM 工具错误用文档形状：`{"output": {"reason": ...}, "is_error": true, "error": "CODE"}`。
- 入口错误用 `Err(SdkError(...))`。
- 失败日志只写 id / 分类 / 原因，不写主人原文或对话内容。
- 宿主探测失败只记录异常类型，不把 HTML/响应体写日志。

## 9. 测试策略

| 层 | 测试 | 说明 |
|---|---|---|
| 数据 | id 唯一、语言/分类/强度合法、日语有罗马音、全部有释义 | 防止手写数据漏字段 |
| 选择 | 语言/分类/强度约束、10 次不重复、mix 日语占比、异常输入 | 纯函数，固定 seed |
| 情境 | 12 个中/日/英/韩关键词 | 防止关键词表退化 |
| 时间 | 跨午夜、边界、坏格式 | 不依赖当前时间 |
| 宿主开关 | loopback URL 校验、响应解析、30 秒缓存、非 loopback 拒绝且不发请求 | 不依赖真实主服务 |
| 提示 | 包含原句、释义、语气、`{MASTER_NAME}`、边界 | 交付契约 |
| 清单 | 入口全 async、工具名、i18n 键集、schema 键集 | 市场/宿主契约 |
| 静态 | 无 requirements.txt / vendor / 外部网络 import | 隐私与打包规则 |

所有测试只用 stdlib；宿主 SDK 不被 import，所以 Linux CI 不需要 N.E.K.O 运行时。

## 10. 为什么不做「更狠」的档位

- 市场审核和真实用户都可能把「狠」理解成攻击；插件定位是**角色扮演式逗弄**。
- 真正有效的「狠」来自角色关系和语境，不是词表里加脏话。
- 3 级已经包含「能一直输也是一种才能」这类更欠揍的句子，但仍在玩闹范围。
- 用户想要更过分的，应该明确去用别的工具，而不是让一个陪伴插件默认越界。