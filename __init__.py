"""N.E.K.O plugin facade: multilingual catgirl taunts ("zako♡").

The plugin owns no model client and no external network client.  It keeps a
hand-written line bank (``lines.py``), picks a line with a small no-repeat
selector, and hands the exact line plus delivery guidance to the host:

* ``neko_taunt`` is the dialogue-time LLM tool; the model speaks the returned
  line in character.
* ``taunt_now`` is the agent-routed entry that returns the same material.
* ``taunt_speak`` is the explicit Plugin Center / UI action that pushes a
  proactive turn, used when no dialogue turn is already in flight.
* ``taunt_proactive`` is the host-proactive-aware push: it only speaks while
  N.E.K.O's own "主动搭话" switch is on.
* ``taunt_preview``, ``taunt_library``, ``taunt_status`` and ``taunt_mode`` are
  read/control entries.

Auto-taunt is opt-in (``auto_taunt = false`` by default), rate-limited and
silent during quiet hours.  When ``follow_host_proactive`` is on it also
follows N.E.K.O's own proactive-chat switch; the only network call is a
read-only loopback GET to the host's ``/api/proactive/mode``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence

from plugin.sdk.plugin import (
    Err,
    NekoPluginBase,
    Ok,
    SdkError,
    get_plugin_logger,
    lifecycle,
    llm_tool,
    neko_plugin,
    plugin_entry,
    timer_interval,
    ui,
)

from . import host_proactive, lines

# ---------------------------------------------------------------------------
# JSON schemas shared by entries and tools
# ---------------------------------------------------------------------------

LANG_ENUM = ["auto", *lines.LANGUAGES, "mix"]
CATEGORY_ENUM = ["auto", *lines.CATEGORIES]

TAUNT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "language": {
            "type": "string",
            "enum": LANG_ENUM,
            "default": "auto",
            "description": (
                "auto = 按插件配置（默认日语 ja）；ja/zh/tw/en/ko/es/fr/de/ru/th/vi/id 指定语言；"
                "mix = 以日语为主随机混入其他语言（日语约 35%）。"
            ),
        },
        "category": {
            "type": "string",
            "enum": CATEGORY_ENUM,
            "default": "auto",
            "description": (
                "auto 会根据 situation 自动判断；也可指定 zako（杂鱼）、clumsy（手笨）、"
                "slow（磨蹭）、lose（输了）、idle（猫娘还没到/等待）、clingy（黏人）、"
                "praise（嘴硬夸奖）。"
            ),
        },
        "intensity": {
            "type": "integer",
            "minimum": 1,
            "maximum": 5,
            "default": 2,
            "description": (
                "1=轻飘飘撒娇，2=标准雌小鬼，3=更欠揍，4=更毒舌，5=极限玩闹（都只是玩闹）。"
                "不传用配置默认值。"
            ),
        },
        "count": {
            "type": "integer",
            "minimum": 1,
            "maximum": 1000,
            "description": "一次说几句（1-1000）。不传用配置里的 taunt_count（还需打开 multi_line）。",
        },
        "situation": {
            "type": "string",
            "maxLength": 300,
            "description": (
                "可选：主人刚发生的事，例如「游戏输了」「等你等太久」「按错键了」。"
                "只用于选分类和让台词更贴情境，不要写隐私信息。"
            ),
        },
    },
    "required": [],
}

LIBRARY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "language": {
            "type": "string",
            "enum": ["all", "ja", "zh", "en", "ko"],
            "default": "all",
            "description": "只看某一语言的台词库；all 看全部。",
        },
        "category": {
            "type": "string",
            "enum": ["all", *lines.CATEGORIES],
            "default": "all",
            "description": "只看某一分类；all 看全部。",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 12,
            "default": 4,
            "description": "返回的示例条数。",
        },
    },
    "required": [],
}

MODE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "enabled": {
            "type": "boolean",
            "description": "true = 开启定时自动嘲讽；false = 关闭。",
        },
        "interval_minutes": {
            "type": "integer",
            "minimum": 0,
            "maximum": 180,
            "default": 0,
            "description": (
                "自动嘲讽间隔（分钟）；0 表示跟随宿主主动搭话间隔（最低 5 分钟），"
                "设置 1-4 会按 5 分钟执行。"
            ),
        },
    },
    "required": ["enabled"],
}

STATUS_SCHEMA: Dict[str, Any] = {"type": "object", "properties": {}, "required": []}

INTENSITY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "intensity": {
            "type": "integer",
            "minimum": 1,
            "maximum": 5,
            "default": 2,
            "description": (
                "杂鱼等级：1 = 轻飘飘的撒娇式，2 = 标准雌小鬼，3 = 更欠揍，"
                "4 = 更毒舌，5 = 极限玩闹（都只是玩闹）。"
            ),
        },
    },
    "required": ["intensity"],
}

COUNT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "count": {
            "type": "integer",
            "minimum": 1,
            "maximum": 1000,
            "default": 1,
            "description": "一次输出几句嘲讽（1-1000，随便填）。混合语言时每句是一种不同的语言。",
        },
    },
    "required": ["count"],
}

STRENGTH_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "strength": {
            "type": "integer",
            "minimum": 0,
            "maximum": 100,
            "default": 100,
            "description": "输出强度 0-100（像思考档位的滑杆）：越低越像普通吐槽，100 为拉满输出。",
        },
    },
    "required": ["strength"],
}

DOUBLE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "enabled": {
            "type": "boolean",
            "default": False,
            "description": "双倍输出开关：打开后多句模式下的句数 ×2，提示词也会要求力度翻倍。",
        },
    },
    "required": ["enabled"],
}

MULTI_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "enabled": {
            "type": "boolean",
            "default": False,
            "description": "是否启用「一次说多句」。关闭时无论句数配置是多少都只回一句。",
        },
    },
    "required": ["enabled"],
}

LANGUAGE_SCHEMA: Dict[str, Any] = {    "type": "object",
    "properties": {
        "language": {
            "type": "string",
            "enum": [*lines.LANGUAGES, "mix"],
            "description": (
                "嘲讽语言：ja/zh/tw/en/ko/es/fr/de/ru/th/vi/id，或 mix（以日语为主的随机混合）。"
                "也接受 auto/中文/English 这类别名。"
            ),
        },
    },
    "required": ["language"],
}

# ---------------------------------------------------------------------------
# Descriptions (written for the dialogue model and for Market reviewers)
# ---------------------------------------------------------------------------

TAUNT_TOOL_DESCRIPTION = (
    "从「猫娘嘲讽语录库」里取一句，交给你用角色口吻说出来。台词覆盖 12 种语言"
    "（中/日/英/韩/繁中/西/法/德/俄/泰/越/印尼），以日语为主（含「杂鱼♡」等雌小鬼台词）。\n\n"
    "调用时机：主人说「骂我」「嘲讽我」「叫我杂鱼」「来点雌小鬼台词」"
    "「用日语嘲讽我」「猫娘还没到，说点什么」；或者主人刚输了/失误了/等太久，"
    "你想主动逗他一句。\n\n"
    "参数：\n"
    "  language: auto（按配置，默认日语）/ 具体语言代码 / mix。"
    "主人没明确要求换语言时传 auto，不要随手传 mix（mix 会一次说两种国家的台词）。\n"    "  category: auto，或 zako / clumsy / slow / lose / idle / clingy / praise。\n"
    "  intensity: 1 轻 / 2 标准 / 3 更欠揍 / 4 更毒舌 / 5 极限玩闹；不传用配置默认值。\n"
    "  situation: 主人刚发生的事，例如「游戏输了」「等你等太久」。\n\n"
    "返回的 line 要原样说出来（最多加一个语气词），不要改成安慰、不要解释台词。"
    "规则：" + lines.TAUNT_RULES
)

TAUNT_NOW_DESCRIPTION = (
    "取一句猫娘嘲讽台词并返回给对话模型，用于「现在立刻嘲讽主人一句」。"
    "覆盖 12 种语言（中/日/英/韩/繁中/西/法/德/俄/泰/越/印尼），以日语为主；"
    "不主动推送消息，由当前对话直接说出来。"
    "适用于「骂我」「嘲讽我」「叫我杂鱼」「用日语嘲讽」「猫娘还没到」等要求。"
)

TAUNT_SPEAK_DESCRIPTION = (
    "让猫娘主动说一句嘲讽：插件会推送一条对话事件，猫娘会单独起一轮回复。"
    "这条入口适合插件中心按钮；**在已经有对话回合时不要同时调用**，"
    "否则会多出一轮。对话中优先用 neko_taunt 或 taunt_now。"
)

TAUNT_PROACTIVE_DESCRIPTION = (
    "按宿主「主动搭话」的开关状态递一句嘲讽：只有 N.E.K.O 的主动搭话开启时才生效，"
    "关闭时安静返回 sent=false，不会打扰主人。默认（proactive_delivery=join）是"
    "「融入」：台词进入上下文但**不另起一轮**，等 N.E.K.O 自己开口时自然说出来；"
    "设成 separate 才会立刻单独说一句。"
    "如果主人明确要求「现在就骂我」，用 taunt_speak 或 taunt_now，不要用这个入口。"
)

TAUNT_PREVIEW_DESCRIPTION = (
    "预览一句嘲讽和同分类的其他例子，不推送、不触发对话。适合「先看看有什么台词」"
    "「给我几个例子」「这句中文什么意思」。"
)

TAUNT_LIBRARY_DESCRIPTION = (
    "查看嘲讽语录库的语言/分类统计和示例。适合「你会哪些嘲讽」「日语的有多少句」"
    "「杂鱼台词给我看看」。"
)

TAUNT_STATUS_DESCRIPTION = (
    "查询嘲讽插件状态：默认语言、默认强度、自动嘲讽是否开启、是否跟随宿主主动搭话、"
    "主动搭话的投递方式（join 融入 / separate 单独）、宿主主动搭话的开关/模式/间隔、"
    "本次已自动嘲讽次数、语录总数和最近用过的台词 id。不会推送消息。"
)

TAUNT_MODE_DESCRIPTION = (
    "开关定时自动嘲讽，并调整间隔。自动嘲讽只在主人明确开启后运行，"
    "默认跟随 N.E.K.O 的主动搭话开关：宿主关闭主动搭话时绝不主动打扰；"
    "间隔传 0 表示跟随宿主主动搭话间隔（最低 5 分钟）。"
    "仍受每次会话上限和免打扰时段限制，关闭时立即停止。"
)

TAUNT_SET_LEVEL_DESCRIPTION = (
    "调整「杂鱼等级」（嘲讽强度）：1 = 轻飘飘，2 = 标准雌小鬼，3 = 更欠揍，"
    "4 = 更毒舌，5 = 极限玩闹。"
    "写入默认强度，之后不指定 intensity 的嘲讽都按这个等级选词；"
    "只影响选词档位，不会解锁任何真正冒犯的内容。也用于控制面板的等级按钮。"
)

TAUNT_SET_LANGUAGE_DESCRIPTION = (
    "选择嘲讽语言：ja/zh/tw/en/ko/es/fr/de/ru/th/vi/id，或 mix（以日语为主的随机混合）。"
    "写入默认语言，之后「骂我一句」这类不指定语言的请求都按它来；单次请求仍可临时指定别的语言。"
    "也接受 auto / 中文 / English / 日语 这类别名。控制面板的语言下拉走的就是这个入口。"
)

TAUNT_SET_COUNT_DESCRIPTION = (
    "设置一次输出几句嘲讽（1-1000，随便填）。1 = 只回一句；2 以上 = 连着说多句。"
    "指定语言时这几句都是同一语言；混合语言（mix）时每句来自不同国家。"
    "需要同时打开「一次说多句」开关（taunt_set_multi）才生效。"
)

TAUNT_SET_STRENGTH_DESCRIPTION = (
    "设置嘲讽的输出强度（0-100，类似 AI 的思考档位滑杆）："
    "越低越像普通吐槽、越克制；越高语气越欠揍；100 为拉满输出（仍然是玩闹，不得越界）。"
    "控制面板的进度条走的就是这个入口，主动搭话与自动嘲讽也按这个强度输出。"
)

TAUNT_SET_DOUBLE_DESCRIPTION = (
    "开关「双倍输出」：关闭时按配置数量正常输出；打开后多句模式下句数 ×2，"
    "提示词也会要求力度翻倍（仍然只是玩闹，不得越界）。"
    "控制面板的 ⚡ 双倍开关走的就是这个入口，主动搭话与自动嘲讽同样生效。"
)

TAUNT_SET_MULTI_DESCRIPTION = (    "开关「一次说多句」：关闭时无论 taunt_count 设成多少都只回一句；"
    "打开后按 taunt_count（1-1000）连着输出。控制面板的开关走的就是这个入口，"
    "主动搭话与自动嘲讽也受它控制。"
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _tool_error(code: str, message: str) -> Dict[str, Any]:
    """The documented LLM-tool error shape."""

    return {"output": {"reason": message}, "is_error": True, "error": code}


def _submitted(result: Any) -> tuple[bool, str]:
    if isinstance(result, Mapping):
        return bool(result.get("submitted")), str(result.get("reason") or "")
    return bool(getattr(result, "submitted", False)), str(getattr(result, "reason", "") or "")


def _lanlan_from_kwargs(kwargs: Mapping[str, Any]) -> str | None:
    ctx = kwargs.get("_ctx")
    if isinstance(ctx, Mapping):
        name = ctx.get("lanlan_name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


@neko_plugin
class NekoTauntPlugin(NekoPluginBase):
    """Small, deterministic taunt generator with an opt-in auto mode."""

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.logger = getattr(ctx, "logger", None) or get_plugin_logger(self.plugin_id, "neko_taunt")
        self._cfg: Dict[str, Any] = dict(lines.DEFAULT_CONFIG)
        self._selector = lines.TauntSelector()
        self._host_probe = host_proactive.HostProactiveProbe()
        self._auto_lock = threading.Lock()
        self._auto_last_at = time.time()
        self._auto_count = 0
        self._last_line_id = ""
        self._last_delivery: Dict[str, Any] = {}
        self._started_at = time.time()
        # Guards the panel write -> config_change reload race: the host can
        # hand back the pre-write dump, which silently reverted a freshly
        # chosen language back to the previous one.
        self._config_write_at = 0.0

    # ------------------------------------------------------------------
    # Config helpers
    # ------------------------------------------------------------------

    def _apply_config(self, cfg: Mapping[str, Any]) -> None:
        raw = cfg.get("taunt") if isinstance(cfg.get("taunt"), Mapping) else cfg
        self._cfg = lines.normalize_config(raw)
        self._selector.set_default_language(self._cfg["default_language"])

    async def _load_config(self) -> Dict[str, Any]:
        cfg = await self.config.dump(timeout=5.0)
        self._apply_config(cfg if isinstance(cfg, Mapping) else {})
        return self._cfg

    async def _read_host_proactive(self, *, force: bool = False) -> host_proactive.HostProactiveState:
        """Probe the host without blocking the plugin's event loop."""

        try:
            return await asyncio.to_thread(self._host_probe.get, force=force)
        except Exception as exc:  # the probe itself should already be total
            self.logger.warning("[neko_taunt] host proactive probe failed: {}", type(exc).__name__)
            return host_proactive.HostProactiveState(False, False, 0, "unknown", "probe_failed")

    def _effective_auto_interval_seconds(
        self,
        host_state: host_proactive.HostProactiveState | None,
    ) -> int:
        """Configured minutes win; 0 means follow the host's own interval."""

        host_interval = 0
        if host_state is not None and host_state.available:
            host_interval = host_state.interval_seconds
        return lines.effective_auto_interval_seconds(
            self._cfg.get("auto_taunt_interval_minutes", 0),
            host_interval_seconds=host_interval,
            follow_host=bool(self._cfg.get("follow_host_proactive", True)),
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @lifecycle(id="startup")
    async def startup(self, **_):
        cfg = await self._load_config()
        self._auto_last_at = time.time()
        self._auto_count = 0
        self.logger.info(
            "[neko_taunt] ready: {} lines, default={}, auto={}",
            len(lines.LINES), cfg["default_language"], cfg["auto_taunt"],
        )
        return Ok({
            "status": "ready",
            "lines": len(lines.LINES),
            "languages": list(lines.LANGUAGES),
            "default_language": cfg["default_language"],
            "auto_taunt": cfg["auto_taunt"],
            "follow_host_proactive": cfg["follow_host_proactive"],
        })

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        self.logger.info("[neko_taunt] shutdown")
        return Ok({"status": "shutdown"})

    @lifecycle(id="config_change")
    async def config_change(self, **_):
        # Our own panel writes emit a config-change reload, and the host may
        # still return the previous dump at that moment.  Reloading then would
        # revert what the user just picked (Korean -> Japanese), so a very
        # recent local write wins.
        if time.time() - self._config_write_at < 5.0:
            self.logger.info("[neko_taunt] config_change skipped (recent local write)")
            return Ok({"status": "reconfigured", "source": "local_write"})
        cfg = await self._load_config()
        self._auto_last_at = time.time()
        self.logger.info(
            "[neko_taunt] config changed: default={}, auto={}",
            cfg["default_language"], cfg["auto_taunt"],
        )
        return Ok({"status": "reconfigured", "auto_taunt": cfg["auto_taunt"]})

    # ------------------------------------------------------------------
    # Selection / delivery
    # ------------------------------------------------------------------

    def _pick_line(
        self,
        *,
        language: Any = "auto",
        category: Any = "auto",
        intensity: Any = None,
        situation: Any = "",
    ) -> lines.TauntLine:
        default_level = int(self._cfg.get("default_intensity", 2))
        if intensity in (None, "", 0, "0"):
            level = default_level
        else:
            level = lines.clamp_intensity(intensity, default_level)
        return self._selector.select(
            language=str(language or "auto"),
            category=str(category or "auto"),
            intensity=level,
            situation=str(situation or ""),
            default_language=str(self._cfg.get("default_language", "ja")),
        )

    def _pick_bundle(
        self,
        *,
        language: Any = "auto",
        category: Any = "auto",
        intensity: Any = None,
        situation: Any = "",
        count: Any = None,
    ) -> List[lines.TauntLine]:
        """Pick one or more lines for a single delivery.

        ``count`` (or the ``taunt_count`` config) decides how many lines go
        out.  ``mix`` returns one line per language (all different); a concrete
        language returns several lines of that same language, never mixing in
        another country.
        """

        default_level = int(self._cfg.get("default_intensity", 2))
        if intensity in (None, "", 0, "0"):
            level = default_level
        else:
            level = lines.clamp_intensity(intensity, default_level)
        if count in (None, "", 0, "0"):
            configured = int(self._cfg.get("taunt_count", 1))
            wanted = configured if self._cfg.get("multi_line") else 1
        else:
            wanted = lines.clamp_count(count)
        # 100% output strength is a real double: a multi-line delivery doubles.
        # (With the switch off the delivery stays one line.)
        if wanted > 1 and bool(self._cfg.get("double_output", False)):
            wanted = min(1000, wanted * 2)
        default_language = str(self._cfg.get("default_language", "ja"))
        requested = lines.normalize_language(language, default_language)
        bundle = self._selector.select_bundle(
            language=requested,
            category=str(category or "auto"),
            intensity=level,
            situation=str(situation or ""),
            count=wanted,
            default_language=default_language,
        )
        if bundle:
            return bundle
        return [
            self._selector.select(
                language=requested if requested in lines.LANGUAGES else "auto",
                category=str(category or "auto"),
                intensity=level,
                situation=str(situation or ""),
                default_language=default_language,
            )
        ]

    def _payload(
        self,
        bundle: Sequence[lines.TauntLine],
        *,
        situation: str = "",
    ) -> Dict[str, Any]:
        line = bundle[0]
        include_romaji = bool(self._cfg.get("include_romaji", True))
        include_translation = bool(self._cfg.get("include_translation", True))
        data = lines.as_payload(
            line,
            include_romaji=include_romaji,
            include_translation=include_translation,
        )
        extra = tuple(bundle[1:])
        if extra:
            languages = "、".join(
                lines.LANGUAGE_NAMES.get(item.lang, item.lang) for item in bundle
            )
            data["summary"] = (
                f"请用{languages}连着嘲讽，各说一句；"
                "每句都要用该语言本来的写法，不要统一翻译。"
            )
            data["mixed"] = True
            data["languages"] = [item.lang for item in bundle]
            data["lines"] = [
                lines.as_payload(
                    item,
                    include_romaji=include_romaji,
                    include_translation=include_translation,
                )
                for item in bundle
            ]
        else:
            data["summary"] = (
                f"请用{data['language_name']}说：『{line.text}』。"
                "只输出这一句，保持猫娘语气；不要翻译成别的语言，不要解释、不要说教。"
            )
        data["instruction"] = lines.delivery_prompt(
            line,
            situation=situation,
            include_romaji=include_romaji,
            include_translation=include_translation,
            extra=extra,
            strength=int(self._cfg.get("output_strength", 100)),
            double=bool(self._cfg.get("double_output", False)),
        )
        self._record_delivery(bundle)
        return data

    def _record_delivery(self, bundle: Sequence[lines.TauntLine]) -> None:
        """Remember exactly what was handed to the host (visible in status)."""

        self._last_delivery = {
            "line_ids": [item.id for item in bundle],
            "languages": [item.lang for item in bundle],
            "texts": [item.text for item in bundle],
            "count": len(bundle),
        }

    def _push_line(
        self,
        bundle: Sequence[lines.TauntLine],
        *,
        situation: str = "",
        auto: bool = False,
        proactive: bool = False,
        join: bool = False,
        target_lanlan: str | None = None,
    ) -> tuple[bool, str]:
        line = bundle[0]
        prompt = lines.delivery_prompt(
            line,
            situation=situation,
            include_romaji=bool(self._cfg.get("include_romaji", True)),
            include_translation=bool(self._cfg.get("include_translation", True)),
            auto=auto,
            extra=tuple(bundle[1:]),
            strength=int(self._cfg.get("output_strength", 100)),
            double=bool(self._cfg.get("double_output", False)),
        )
        if proactive:
            event_type = "proactive_taunt"
        elif auto:
            event_type = "auto_taunt"
        else:
            event_type = "taunt"
        # "read" delivers the line into the host's next turn without starting
        # one, so a proactive taunt rides along with N.E.K.O's own proactive
        # chat instead of opening a second dialogue round.
        behavior = "read" if join else "respond"
        self._record_delivery(bundle)
        result = self.push_message(
            visibility=[],
            ai_behavior=behavior,
            parts=[{"type": "text", "text": prompt}],
            source="neko_taunt",
            priority=5 if proactive else (4 if auto else 7),
            target_lanlan=target_lanlan or None,
            metadata={
                "event_type": event_type,
                "delivery": behavior,
                "line_id": line.id,
                "language": line.lang,
                "category": line.category,
                "intensity": line.intensity,
            },
        )
        submitted, reason = _submitted(result)
        if not submitted:
            self.logger.warning("[neko_taunt] push rejected: {}", reason or "unknown")
        return submitted, reason

    # ------------------------------------------------------------------
    # Control panel (hosted UI)
    # ------------------------------------------------------------------

    @ui.context(id="taunt_panel", title="杂鱼等级")
    async def taunt_panel_context(self):
        """Provide ``props.state`` for ``ui/panel.tsx``.

        Pure read: the panel preview must not spend the selector's no-repeat
        history, so it uses ``lines.sample_lines`` instead of ``select``.
        """

        level = int(self._cfg.get("default_intensity", 2))
        # Preview the language the next taunt would actually use.  `auto` and
        # `mix` resolve to Japanese here (that is also the bank's centre).
        configured = str(self._cfg.get("default_language", "ja"))
        chosen = configured if configured in (*lines.LANGUAGES, "mix") else "ja"
        if chosen == "mix":
            language = "mix"
            mixed = lines.sample_mixed(level, count=2)
            samples = [lines.as_payload(item) for item in mixed]
            language_name = "混合语言"
            language_native = "Mix"
        else:
            language = chosen
            samples = [
                lines.as_payload(line)
                for line in lines.sample_lines(level, language=language)
            ]
            language_name = lines.LANGUAGE_NAMES.get(language, language)
            language_native = lines.LANGUAGE_NATIVE_NAMES.get(language, language)
        library = lines.counts()
        return {
            "intensity": level,
            "min_intensity": 1,
            "max_intensity": 5,
            "intensity_name": lines.INTENSITY_LABELS.get(level, ""),
            "taunt_count": int(self._cfg.get("taunt_count", 1)),
            "output_strength": int(self._cfg.get("output_strength", 100)),
            "double_output": bool(self._cfg.get("double_output", False)),
            "multi_line": bool(self._cfg.get("multi_line", False)),
            "min_count": 1,
            "max_count": 1000,
            "default_language": chosen,
            "languages": list(lines.language_options()),
            "language": language,
            "language_name": language_name,
            "language_native": language_native,
            "sample": samples[0] if samples else None,
            "samples": samples,
            "library_total": library["total"],
            "by_language": library["by_language"],
            "auto_taunt": bool(self._cfg.get("auto_taunt", False)),
        }

    # ------------------------------------------------------------------
    # LLM tool
    # ------------------------------------------------------------------

    @llm_tool(
        name="neko_taunt",
        description=TAUNT_TOOL_DESCRIPTION,
        parameters=TAUNT_SCHEMA,
        timeout=10.0,
    )
    async def neko_taunt_tool(
        self,
        *,
        language: Any = "auto",
        category: Any = "auto",
        intensity: Any = None,
        situation: Any = "",
        count: Any = None,
        **_: Any,
    ):
        try:
            bundle = self._pick_bundle(
                language=language,
                category=category,
                intensity=intensity,
                situation=situation,
                count=count,
            )
        except Exception as exc:  # never leak a raw exception into the conversation
            self.logger.exception("[neko_taunt] selection failed")
            return _tool_error("SELECTION_FAILED", f"台词选择失败（{type(exc).__name__}），稍后再试。")
        self._last_line_id = bundle[0].id
        return self._payload(bundle, situation=str(situation or ""))

    # ------------------------------------------------------------------
    # Entries: generation and delivery
    # ------------------------------------------------------------------

    @plugin_entry(
        id="taunt_now",
        name="现在嘲讽我一句",
        description=TAUNT_NOW_DESCRIPTION,
        input_schema=TAUNT_SCHEMA,
        llm_result_fields=["summary", "line", "instruction"],
        metadata={"result_kind": "event", "expires_in_s": 60},
    )
    async def taunt_now_entry(
        self,
        *,
        language: Any = "auto",
        category: Any = "auto",
        intensity: Any = None,
        situation: Any = "",
        count: Any = None,
        **_,
    ):
        try:
            bundle = self._pick_bundle(
                language=language,
                category=category,
                intensity=intensity,
                situation=situation,
                count=count,
            )
        except Exception as exc:
            self.logger.exception("[neko_taunt] taunt_now selection failed")
            return Err(SdkError(f"台词选择失败（{type(exc).__name__}）"))
        self._last_line_id = bundle[0].id
        return Ok(self._payload(bundle, situation=str(situation or "")))

    @ui.action(
        id="taunt_speak",
        label="让猫娘嘲讽一句",
        icon="message-circle",
        tone="primary",
        order=10,
    )
    @plugin_entry(
        id="taunt_speak",
        name="让猫娘主动嘲讽一句",
        description=TAUNT_SPEAK_DESCRIPTION,
        input_schema=TAUNT_SCHEMA,
        llm_result_fields=["summary"],
        metadata={"result_kind": "event", "expires_in_s": 30},
    )
    async def taunt_speak_entry(
        self,
        *,
        language: Any = "auto",
        category: Any = "auto",
        intensity: Any = None,
        situation: Any = "",
        count: Any = None,
        **kwargs: Any,
    ):
        try:
            bundle = self._pick_bundle(
                language=language,
                category=category,
                intensity=intensity,
                situation=situation,
                count=count,
            )
        except Exception as exc:
            self.logger.exception("[neko_taunt] taunt_speak selection failed")
            return Err(SdkError(f"台词选择失败（{type(exc).__name__}）"))
        line = bundle[0]
        self._last_line_id = line.id
        submitted, reason = self._push_line(
            bundle,
            situation=str(situation or ""),
            target_lanlan=_lanlan_from_kwargs(kwargs),
        )
        if not submitted:
            return Err(SdkError(f"嘲讽没有送出去（{reason or 'transport unavailable'}）"))
        payload: Dict[str, Any] = {
            "summary": f"已经让猫娘用{lines.LANGUAGE_NAMES[line.lang]}说：『{line.text}』。",
            "line": line.text,
            "language": line.lang,
            "category": line.category,
            "intensity": line.intensity,
            "line_id": line.id,
            "submitted": True,
        }
        if len(bundle) > 1:
            payload["mixed"] = True
            payload["languages"] = [item.lang for item in bundle]
            payload["lines"] = [item.text for item in bundle]
        return Ok(payload)

    @plugin_entry(
        id="taunt_proactive",
        name="主动搭话式嘲讽",
        description=TAUNT_PROACTIVE_DESCRIPTION,
        input_schema=TAUNT_SCHEMA,
        llm_result_fields=["summary", "line"],
        metadata={"result_kind": "event", "expires_in_s": 30},
    )
    async def taunt_proactive_entry(
        self,
        *,
        language: Any = "auto",
        category: Any = "auto",
        intensity: Any = None,
        situation: Any = "",
        count: Any = None,
        **kwargs: Any,
    ):
        host_state = await self._read_host_proactive(force=True)
        if not host_state.available:
            return Ok({
                "summary": "读不到 N.E.K.O 的主动搭话设置，这次没有打扰主人。",
                "sent": False,
                "reason": "host_unavailable",
                "host_proactive": host_state.as_dict(),
            })
        if not host_state.enabled:
            return Ok({
                "summary": "N.E.K.O 的主动搭话开关是关闭的，这次没有打扰主人。",
                "sent": False,
                "reason": "host_proactive_off",
                "host_proactive": host_state.as_dict(),
            })
        try:
            bundle = self._pick_bundle(
                language=language,
                category=category,
                intensity=intensity,
                situation=situation,
                count=count,
            )
        except Exception as exc:
            self.logger.exception("[neko_taunt] taunt_proactive selection failed")
            return Err(SdkError(f"台词选择失败（{type(exc).__name__}）"))
        line = bundle[0]
        self._last_line_id = line.id
        join = str(self._cfg.get("proactive_delivery", "join")) == "join"
        submitted, reason = self._push_line(
            bundle,
            situation=str(situation or "这是猫娘主动搭话时顺便说的一句。"),
            proactive=True,
            join=join,
            target_lanlan=_lanlan_from_kwargs(kwargs),
        )
        if not submitted:
            return Err(SdkError(f"主动搭话没有送出去（{reason or 'transport unavailable'}）"))
        delivery = "join" if join else "separate"
        summary = (
            f"已经把一句{lines.LANGUAGE_NAMES[line.lang]}的嘲讽交给猫娘，"
            + (
                "会在 N.E.K.O 下次主动搭话时自然说出来。"
                if join
                else "让她现在就单独说一句。"
            )
        )
        return Ok({
            "summary": summary,
            "line": line.text,
            "language": line.lang,
            "category": line.category,
            "intensity": line.intensity,
            "line_id": line.id,
            "mixed": len(bundle) > 1,
            "languages": [item.lang for item in bundle],
            "sent": True,
            "delivery": delivery,
            "joined_host_turn": join,
            "host_proactive": host_state.as_dict(),
        })

    # ------------------------------------------------------------------
    # Entries: library / preview / status / mode
    # ------------------------------------------------------------------

    @ui.action(id="taunt_preview", label="预览一句嘲讽", icon="eye", order=20)
    @plugin_entry(
        id="taunt_preview",
        name="预览嘲讽台词",
        description=TAUNT_PREVIEW_DESCRIPTION,
        input_schema=TAUNT_SCHEMA,
        llm_result_fields=["summary", "line", "variants"],
        metadata={"result_kind": "event", "expires_in_s": 120},
    )
    async def taunt_preview_entry(
        self,
        *,
        language: Any = "auto",
        category: Any = "auto",
        intensity: Any = None,
        situation: Any = "",
        count: Any = None,
        **_,
    ):
        try:
            line = self._pick_line(
                language=language,
                category=category,
                intensity=intensity,
                situation=situation,
                count=count,
            )
        except Exception as exc:
            return Err(SdkError(f"台词选择失败（{type(exc).__name__}）"))
        self._last_line_id = line.id
        variants: List[Dict[str, Any]] = []
        for other in lines.LINES:
            if other.id == line.id:
                continue
            if other.lang == line.lang and other.category == line.category:
                variants.append(lines.as_payload(other))
            if len(variants) >= 3:
                break
        data = self._payload([line], situation=str(situation or ""))
        data["variants"] = variants
        data["summary"] = (
            f"{lines.LANGUAGE_NAMES[line.lang]}·{data['category_name']}："
            f"{line.text}（{line.meaning}）"
        )
        return Ok(data)

    @ui.action(id="taunt_library", label="查看嘲讽语录库", icon="book-open", order=30)
    @plugin_entry(
        id="taunt_library",
        name="查看嘲讽语录库",
        description=TAUNT_LIBRARY_DESCRIPTION,
        input_schema=LIBRARY_SCHEMA,
        llm_result_fields=["summary"],
        metadata={"result_kind": "event", "expires_in_s": 300},
    )
    async def taunt_library_entry(
        self,
        *,
        language: Any = "all",
        category: Any = "all",
        limit: Any = 4,
        **_,
    ):
        lang = str(language or "all").strip().lower()
        cat = str(category or "all").strip().lower()
        try:
            count = max(1, min(12, int(limit)))
        except (TypeError, ValueError):
            count = 4
        data = lines.library_summary(
            language=None if lang in {"", "all"} else lang,
            category=None if cat in {"", "all"} else cat,
            limit=count,
        )
        by_lang = data["by_language"]
        data["summary"] = (
            f"语录库共 {data['total']} 句：日语 {by_lang.get('ja', 0)}、"
            f"中文 {by_lang.get('zh', 0)}、英语 {by_lang.get('en', 0)}、"
            f"韩语 {by_lang.get('ko', 0)}。"
        )
        return Ok(data)

    @ui.action(id="taunt_status", label="刷新嘲讽插件状态", icon="refresh", order=40)
    @plugin_entry(
        id="taunt_status",
        name="查询嘲讽插件状态",
        description=TAUNT_STATUS_DESCRIPTION,
        input_schema=STATUS_SCHEMA,
        llm_result_fields=["summary"],
        metadata={"result_kind": "event", "expires_in_s": 60},
    )
    async def taunt_status_entry(self, **_):
        with self._auto_lock:
            auto_count = self._auto_count
            auto_last_at = self._auto_last_at
        host_state = await self._read_host_proactive(force=True)
        effective_interval = self._effective_auto_interval_seconds(host_state)
        host_note = ""
        if self._cfg.get("follow_host_proactive", True):
            host_note = (
                "；跟随宿主主动搭话（已开启）"
                if host_state.available and host_state.enabled
                else "；跟随宿主主动搭话（当前关闭或不可用，自动嘲讽不会触发）"
            )
        data = {
            "summary": (
                f"语录 {len(lines.LINES)} 句，默认语言 {self._cfg['default_language']}，"
                f"默认强度 {self._cfg['default_intensity']}，"
                f"自动嘲讽 {'开启' if self._cfg['auto_taunt'] else '关闭'}"
                f"（本次已 {auto_count}/{self._cfg['auto_taunt_max_per_session']} 次）"
                f"{host_note}。"
            ),
            "config": dict(self._cfg),
            "proactive_delivery": str(self._cfg.get("proactive_delivery", "join")),
            "counts": lines.counts(),
            "auto_count": auto_count,
            "auto_last_at": auto_last_at,
            "effective_auto_interval_seconds": effective_interval,
            "host_proactive": host_state.as_dict(),
            "started_at": self._started_at,
            "last_line_id": self._last_line_id,
            "last_delivery": dict(self._last_delivery),
            "recent_line_ids": list(self._selector.recent_ids),
        }
        return Ok(data)

    @plugin_entry(
        id="taunt_mode",
        name="开关定时自动嘲讽",
        description=TAUNT_MODE_DESCRIPTION,
        input_schema=MODE_SCHEMA,
        llm_result_fields=["summary"],
        metadata={"result_kind": "event", "expires_in_s": 30},
    )
    async def taunt_mode_entry(
        self,
        *,
        enabled: Any,
        interval_minutes: Any = None,
        **_,
    ):
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() in {"1", "true", "yes", "on", "开", "开启"}
        enabled = bool(enabled)
        interval: int | None
        if interval_minutes in (None, ""):
            interval = None
        else:
            try:
                interval = int(interval_minutes)
            except (TypeError, ValueError):
                interval = None

        update: Dict[str, Any] = {"auto_taunt": enabled}
        if interval is not None:
            update["auto_taunt_interval_minutes"] = max(0, min(180, interval))
        self._cfg.update(lines.normalize_config({**self._cfg, **update}))
        with self._auto_lock:
            self._auto_last_at = time.time()
            if not enabled:
                self._auto_count = 0

        persisted = False
        try:
            await self.config.update({"taunt": dict(self._cfg)}, timeout=5.0)
            persisted = True
            self._config_write_at = time.time()
        except Exception as exc:
            self.logger.warning("[neko_taunt] config persist failed: {}", type(exc).__name__)

        minutes = self._cfg["auto_taunt_interval_minutes"]
        follow_host = bool(self._cfg.get("follow_host_proactive", True))
        if enabled and minutes == 0 and follow_host:
            interval_note = "，跟随 N.E.K.O 主动搭话间隔（最低 5 分钟）"
        elif enabled:
            interval_note = f"，间隔 {minutes} 分钟"
        else:
            interval_note = ""
        summary = (
            f"自动嘲讽已{'开启' if enabled else '关闭'}"
            + interval_note
            + ("（已写入配置）" if persisted else "（仅本次运行生效）")
        )
        return Ok({
            "summary": summary,
            "auto_taunt": enabled,
            "interval_minutes": minutes,
            "follow_host_proactive": follow_host,
            "persisted": persisted,
        })

    @ui.action(
        id="taunt_set_intensity",
        label="调整杂鱼等级",
        icon="sliders",
        tone="primary",
        order=50,
    )
    @plugin_entry(
        id="taunt_set_intensity",
        name="调整杂鱼等级强度",
        description=TAUNT_SET_LEVEL_DESCRIPTION,
        input_schema=INTENSITY_SCHEMA,
        llm_result_fields=["summary"],
        metadata={"result_kind": "event", "expires_in_s": 30},
    )
    async def taunt_set_intensity_entry(
        self,
        *,
        intensity: Any = None,
        **_,
    ):
        previous = int(self._cfg.get("default_intensity", 2))
        level = lines.clamp_intensity(intensity, previous)
        self._cfg = lines.normalize_config({**self._cfg, "default_intensity": level})

        persisted = False
        try:
            await self.config.update({"taunt": dict(self._cfg)}, timeout=5.0)
            persisted = True
            self._config_write_at = time.time()
        except Exception as exc:
            self.logger.warning("[neko_taunt] config persist failed: {}", type(exc).__name__)

        name = lines.INTENSITY_LABELS.get(level, "")
        sample = lines.sample_lines(level)
        summary = (
            f"杂鱼等级已调到 {level} 级（{name}）"
            + ("（已写入配置）" if persisted else "（仅本次运行生效）")
        )
        self.logger.info("[neko_taunt] intensity {} -> {}", previous, level)
        return Ok({
            "summary": summary,
            "intensity": level,
            "intensity_name": name,
            "previous_intensity": previous,
            "persisted": persisted,
            "sample": lines.as_payload(sample[0]) if sample else None,
        })

    @ui.action(
        id="taunt_set_language",
        label="选择嘲讽语言",
        icon="languages",
        tone="default",
        order=60,
    )
    @plugin_entry(
        id="taunt_set_language",
        name="选择嘲讽语言",
        description=TAUNT_SET_LANGUAGE_DESCRIPTION,
        input_schema=LANGUAGE_SCHEMA,
        llm_result_fields=["summary"],
        metadata={"result_kind": "event", "expires_in_s": 30},
    )
    async def taunt_set_language_entry(
        self,
        *,
        language: Any = None,
        **_,
    ):
        previous = str(self._cfg.get("default_language", "ja"))
        resolved = lines.normalize_language(language, previous)
        if resolved not in (*lines.LANGUAGES, "mix"):
            resolved = "ja"
        self._cfg = lines.normalize_config({**self._cfg, "default_language": resolved})

        persisted = False
        try:
            await self.config.update({"taunt": dict(self._cfg)}, timeout=5.0)
            persisted = True
            self._config_write_at = time.time()
        except Exception as exc:
            self.logger.warning("[neko_taunt] config persist failed: {}", type(exc).__name__)

        name = "混合语言" if resolved == "mix" else lines.LANGUAGE_NAMES.get(resolved, resolved)
        preview_language = resolved if resolved in lines.LANGUAGES else "ja"
        sample = lines.sample_lines(
            int(self._cfg.get("default_intensity", 2)),
            language=preview_language,
        )
        summary = (
            f"嘲讽语言已设为 {name}"
            + ("（已写入配置）" if persisted else "（仅本次运行生效）")
        )
        self.logger.info("[neko_taunt] language {} -> {}", previous, resolved)
        return Ok({
            "summary": summary,
            "language": resolved,
            "language_name": name,
            "previous_language": previous,
            "persisted": persisted,
            "sample": lines.as_payload(sample[0]) if sample else None,
        })

    @ui.action(
        id="taunt_set_strength",
        label="设置输出强度",
        icon="sliders",
        tone="default",
        order=65,
    )
    @plugin_entry(
        id="taunt_set_strength",
        name="设置输出强度",
        description=TAUNT_SET_STRENGTH_DESCRIPTION,
        input_schema=STRENGTH_SCHEMA,
        llm_result_fields=["summary"],
        metadata={"result_kind": "event", "expires_in_s": 30},
    )
    async def taunt_set_strength_entry(
        self,
        *,
        strength: Any = None,
        **_,
    ):
        previous = int(self._cfg.get("output_strength", 100))
        resolved = lines.clamp_strength(strength, previous)
        self._cfg = lines.normalize_config({**self._cfg, "output_strength": resolved})

        persisted = False
        try:
            await self.config.update({"taunt": dict(self._cfg)}, timeout=5.0)
            persisted = True
            self._config_write_at = time.time()
        except Exception as exc:
            self.logger.warning("[neko_taunt] config persist failed: {}", type(exc).__name__)

        summary = (
            f"嘲讽输出强度已设为 {resolved}%"
            + ("（拉满！）" if resolved >= 100 else "")
            + ("（已写入配置）" if persisted else "（仅本次运行生效）")
        )
        self.logger.info("[neko_taunt] strength {} -> {}", previous, resolved)
        return Ok({
            "summary": summary,
            "strength": resolved,
            "previous_strength": previous,
            "persisted": persisted,
        })

    @ui.action(
        id="taunt_set_double",
        label="双倍输出开关",
        icon="zap",
        tone="default",
        order=78,
    )
    @plugin_entry(
        id="taunt_set_double",
        name="开关双倍输出",
        description=TAUNT_SET_DOUBLE_DESCRIPTION,
        input_schema=DOUBLE_SCHEMA,
        llm_result_fields=["summary"],
        metadata={"result_kind": "event", "expires_in_s": 30},
    )
    async def taunt_set_double_entry(
        self,
        *,
        enabled: Any = None,
        **_,
    ):
        previous = bool(self._cfg.get("double_output", False))
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() in {"1", "true", "yes", "on", "开", "开启"}
        enabled = bool(enabled)
        self._cfg = lines.normalize_config({**self._cfg, "double_output": enabled})

        persisted = False
        try:
            await self.config.update({"taunt": dict(self._cfg)}, timeout=5.0)
            persisted = True
            self._config_write_at = time.time()
        except Exception as exc:
            self.logger.warning("[neko_taunt] config persist failed: {}", type(exc).__name__)

        summary = (
            "「双倍输出」已" + ("开启：句数 ×2" if enabled else "关闭：正常数量")
            + ("（已写入配置）" if persisted else "（仅本次运行生效）")
        )
        self.logger.info("[neko_taunt] double_output {} -> {}", previous, enabled)
        return Ok({
            "summary": summary,
            "double_output": enabled,
            "previous": previous,
            "persisted": persisted,
        })

    @ui.action(
        id="taunt_set_count",
        label="设置每次说几句",
        icon="hash",
        tone="default",
        order=70,
    )
    @plugin_entry(
        id="taunt_set_count",
        name="设置每次说几句",
        description=TAUNT_SET_COUNT_DESCRIPTION,
        input_schema=COUNT_SCHEMA,
        llm_result_fields=["summary"],
        metadata={"result_kind": "event", "expires_in_s": 30},
    )
    async def taunt_set_count_entry(
        self,
        *,
        count: Any = None,
        **_,
    ):
        previous = int(self._cfg.get("taunt_count", 1))
        resolved = lines.clamp_count(count, previous)
        self._cfg = lines.normalize_config({**self._cfg, "taunt_count": resolved})

        persisted = False
        try:
            await self.config.update({"taunt": dict(self._cfg)}, timeout=5.0)
            persisted = True
            self._config_write_at = time.time()
        except Exception as exc:
            self.logger.warning("[neko_taunt] config persist failed: {}", type(exc).__name__)

        summary = (
            f"每次嘲讽已设为 {resolved} 句"
            + ("（已写入配置）" if persisted else "（仅本次运行生效）")
        )
        self.logger.info("[neko_taunt] count {} -> {}", previous, resolved)
        return Ok({
            "summary": summary,
            "count": resolved,
            "previous_count": previous,
            "persisted": persisted,
        })

    @ui.action(
        id="taunt_set_multi",
        label="一次说多句",
        icon="list",
        tone="default",
        order=75,
    )
    @plugin_entry(
        id="taunt_set_multi",
        name="开关一次说多句",
        description=TAUNT_SET_MULTI_DESCRIPTION,
        input_schema=MULTI_SCHEMA,
        llm_result_fields=["summary"],
        metadata={"result_kind": "event", "expires_in_s": 30},
    )
    async def taunt_set_multi_entry(
        self,
        *,
        enabled: Any = None,
        **_,
    ):
        previous = bool(self._cfg.get("multi_line", False))
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() in {"1", "true", "yes", "on", "开", "开启"}
        enabled = bool(enabled)
        self._cfg = lines.normalize_config({**self._cfg, "multi_line": enabled})

        persisted = False
        try:
            await self.config.update({"taunt": dict(self._cfg)}, timeout=5.0)
            persisted = True
            self._config_write_at = time.time()
        except Exception as exc:
            self.logger.warning("[neko_taunt] config persist failed: {}", type(exc).__name__)

        summary = (
            f"「一次说多句」已{'开启' if enabled else '关闭'}"
            + (f"，每次 {int(self._cfg.get('taunt_count', 1))} 句" if enabled else "，只回一句")
            + ("（已写入配置）" if persisted else "（仅本次运行生效）")
        )
        self.logger.info("[neko_taunt] multi_line {} -> {}", previous, enabled)
        return Ok({
            "summary": summary,
            "multi_line": enabled,
            "count": int(self._cfg.get("taunt_count", 1)) if enabled else 1,
            "previous": previous,
            "persisted": persisted,
        })

    # ------------------------------------------------------------------
    # Opt-in timer
    # ------------------------------------------------------------------

    @timer_interval(
        id="auto_taunt_tick",
        seconds=60,
        name="自动嘲讽检查",
        auto_start=True,
    )
    async def auto_taunt_tick(self, **_):
        if not self._cfg.get("auto_taunt"):
            return Ok({"skipped": "disabled"})

        if lines.in_quiet_hours(datetime.now(), str(self._cfg.get("quiet_hours", ""))):
            return Ok({"skipped": "quiet_hours"})

        host_state: host_proactive.HostProactiveState | None = None
        if self._cfg.get("follow_host_proactive", True):
            host_state = await self._read_host_proactive()
            if not host_state.available:
                return Ok({"skipped": "host_unavailable"})
            if not host_state.enabled:
                return Ok({"skipped": "host_proactive_off"})

        now = time.time()
        interval_seconds = self._effective_auto_interval_seconds(host_state)
        max_per_session = max(1, int(self._cfg.get("auto_taunt_max_per_session", 8)))

        with self._auto_lock:
            if self._auto_count >= max_per_session:
                return Ok({"skipped": "session_cap"})
            if now - self._auto_last_at < interval_seconds:
                return Ok({"skipped": "interval"})
            # Reserve this slot before the (synchronous) push so two ticks
            # cannot both pass the checks.
            self._auto_last_at = now

        category = self._cfg.get("auto_taunt_category", "auto")
        bundle = self._pick_bundle(
            language="auto",
            category=category,
            situation="这是自动嘲讽：主人已经有一阵子没动静了。",
        )
        line = bundle[0]
        submitted, reason = self._push_line(
            bundle,
            auto=True,
            join=str(self._cfg.get("proactive_delivery", "join")) == "join",
        )
        if not submitted:
            with self._auto_lock:
                self._auto_last_at = 0.0
            return Ok({"sent": False, "reason": reason, "line_id": line.id})

        with self._auto_lock:
            self._auto_count += 1
            count = self._auto_count
        self._last_line_id = line.id
        self.logger.info("[neko_taunt] auto taunt sent ({}), line={}", count, line.id)
        return Ok({
            "sent": True,
            "line_id": line.id,
            "auto_count": count,
            "follow_host_proactive": bool(self._cfg.get("follow_host_proactive", True)),
            "host_proactive": host_state.as_dict() if host_state is not None else None,
        })