"""Multilingual taunt line bank and selection logic for the N.E.K.O plugin.

This module is deliberately SDK-free.  The plugin facade imports it, and the
portable test suite imports it directly on Linux CI without a N.E.K.O host.

The bank is intentionally small and hand-written rather than generated: every
line has a stable id, a language, a category, an intensity, a Chinese meaning
and (for Japanese) a romaji reading.  The dialogue model receives the line plus
its meaning and is told to say the line in character.
"""

from __future__ import annotations

import random
import re
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

LANGUAGES: tuple[str, ...] = (
    "ja", "zh", "tw", "en", "ko", "es", "fr", "de", "ru", "th", "vi", "id",
)

LANGUAGE_NAMES: dict[str, str] = {
    "ja": "日语",
    "zh": "中文",
    "tw": "繁中",
    "en": "英语",
    "ko": "韩语",
    "es": "西班牙语",
    "fr": "法语",
    "de": "德语",
    "ru": "俄语",
    "th": "泰语",
    "vi": "越南语",
    "id": "印尼语",
}

LANGUAGE_NATIVE_NAMES: dict[str, str] = {
    "ja": "日本語",
    "zh": "中文",
    "tw": "繁體中文",
    "en": "English",
    "ko": "한국어",
    "es": "Español",
    "fr": "Français",
    "de": "Deutsch",
    "ru": "Русский",
    "th": "ไทย",
    "vi": "Tiếng Việt",
    "id": "Bahasa Indonesia",
}

CATEGORIES: tuple[str, ...] = (
    "zako",      # 杂鱼 / 实力
    "clumsy",    # 手笨 / 失误
    "slow",      # 反应慢 / 磨蹭
    "lose",      # 输了 / 失败
    "idle",      # 猫娘还没到 / 等待
    "clingy",    # 黏人 / 求关注
    "praise",    # 傲娇式夸奖
)

CATEGORY_LABELS: dict[str, dict[str, str]] = {
    "zako": {"zh": "杂鱼", "ja": "雑魚", "en": "zako", "ko": "자코"},
    "clumsy": {"zh": "手笨", "ja": "ドジ", "en": "clumsy", "ko": "덤벙"},
    "slow": {"zh": "磨蹭", "ja": "のろま", "en": "slow", "ko": "느림"},
    "lose": {"zh": "输了", "ja": "負け", "en": "lost", "ko": "패배"},
    "idle": {"zh": "还没到", "ja": "待機", "en": "waiting", "ko": "대기"},
    "clingy": {"zh": "黏人", "ja": "構って", "en": "clingy", "ko": "애정"},
    "praise": {"zh": "嘴硬夸奖", "ja": "ツンデレ", "en": "tsundere", "ko": "츤데레"},
}

INTENSITY_LABELS: dict[int, str] = {
    1: "轻飘飘的撒娇式",
    2: "标准雌小鬼",
    3: "更欠揍（仍然只是玩闹）",
    4: "更毒舌（嘴欠，但不伤人）",
    5: "极限玩闹（最欠揍，仍不越界）",
}

TAUNT_RULES = (
    "只许玩闹式嘲讽：不许人身攻击、外貌/身材/家庭/创伤、歧视、性暗示、威胁或诅咒。"
    "主人说停、说不想听、或者情绪不对时立刻收住，换成正常语气。"
)

DEFAULT_CONFIG: dict[str, Any] = {
    "default_language": "ja",
    "default_intensity": 2,
    "output_strength": 100,
    "multi_line": False,
    "double_output": False,
    "taunt_count": 1,
    "auto_taunt": False,
    "auto_taunt_interval_minutes": 0,
    "auto_taunt_max_per_session": 8,
    "auto_taunt_category": "auto",
    "quiet_hours": "23:00-08:00",
    "include_romaji": True,
    "include_translation": True,
    "follow_host_proactive": True,
    "proactive_delivery": "join",
}

# How a proactive taunt reaches the host:
#   join     -> ai_behavior="read": the line enters the context of the host's
#               own next proactive turn instead of starting a new one.
#   separate -> ai_behavior="respond": the taunt starts its own turn right now.
PROACTIVE_DELIVERIES: tuple[str, ...] = ("join", "separate")

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TauntLine:
    """One hand-written taunt line."""

    id: str
    lang: str
    category: str
    intensity: int
    text: str
    romaji: str = ""
    meaning: str = ""
    tone: str = ""

    def as_payload(
        self,
        *,
        include_romaji: bool = True,
        include_translation: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "line_id": self.id,
            "language": self.lang,
            "language_name": LANGUAGE_NAMES.get(self.lang, self.lang),
            "language_native": LANGUAGE_NATIVE_NAMES.get(self.lang, self.lang),
            "category": self.category,
            "category_name": CATEGORY_LABELS.get(self.category, {}).get("zh", self.category),
            "intensity": self.intensity,
            "intensity_name": INTENSITY_LABELS.get(self.intensity, ""),
            "text": self.text,
            "tone": self.tone,
        }
        if include_romaji and self.romaji:
            payload["romaji"] = self.romaji
        if include_translation and self.meaning:
            payload["translation_zh"] = self.meaning
        return payload


def _l(
    line_id: str,
    lang: str,
    category: str,
    intensity: int,
    text: str,
    romaji: str = "",
    meaning: str = "",
    tone: str = "",
) -> TauntLine:
    return TauntLine(line_id, lang, category, intensity, text, romaji, meaning, tone)


# ---------------------------------------------------------------------------
# The bank
# ---------------------------------------------------------------------------
# Naming: <language>-<category>-<two digits>.  IDs never change after release;
# changing a line means adding a new id (the market rules forbid reusing a
# published version, and stable ids make cache/diagnostics readable).
#
# Japanese is intentionally the largest section (about half of the bank), as
# requested.  Every Japanese line carries a romaji reading so the dialogue
# model can pronounce it without guessing.

LINES: tuple[TauntLine, ...] = (
    # ---------------------------------------------------------------- Japanese
    # zako
    _l("ja-zako-01", "ja", "zako", 1,
       "ふふっ、ざぁこ♡ ざぁこ♡",
       "fufu, zaa-ko♡ zaa-ko♡",
       "呵呵，杂鱼♡ 杂鱼♡", "轻飘飘地拖长音"),
    _l("ja-zako-02", "ja", "zako", 2,
       "え〜？ これで本気なの？ ざぁこ♡",
       "ee~? kore de honki na no? zaa-ko♡",
       "诶～？这就是认真的？杂鱼♡", "假装惊讶"),
    _l("ja-zako-03", "ja", "zako", 2,
       "はい、ざぁこ〜♡ おにーさん、弱すぎ♡",
       "hai, zaa-ko~♡ onii-san, yowasugi♡",
       "好，杂鱼～♡ 哥哥，太弱了♡", "得意洋洋"),
    _l("ja-zako-04", "ja", "zako", 2,
       "こんなこともできないの？ ざぁこ♡",
       "konna koto mo dekinai no? zaa-ko♡",
       "连这都做不到？杂鱼♡", "歪头嘲笑"),
    _l("ja-zako-05", "ja", "zako", 2,
       "あたしの足元にも及ばないね、ざぁこ♡",
       "atashi no ashimoto ni mo oyobanai ne, zaa-ko♡",
       "连我的脚边都够不着呢，杂鱼♡", "居高临下"),
    _l("ja-zako-06", "ja", "zako", 1,
       "つよつよアピールご苦労さま♡ でもざぁこ♡",
       "tsuyotsuyo apiiru gokurousama♡ demo zaa-ko♡",
       "辛苦你装强了♡ 但还是杂鱼♡", "笑眯眯"),
    _l("ja-zako-07", "ja", "zako", 2,
       "その程度で満足？ ざぁこ♡",
       "sono teido de manzoku? zaa-ko♡",
       "就这点程度就满足？杂鱼♡", "冷淡地补刀"),
    _l("ja-zako-08", "ja", "zako", 3,
       "おにーさんの必死な顔、ちょっと笑っちゃう♡ ざぁこ♡",
       "onii-san no hisshi na kao, chotto waratchau♡ zaa-ko♡",
       "哥哥拼命的样子，有点好笑♡ 杂鱼♡", "坏心眼"),
    _l("ja-zako-09", "ja", "zako", 2,
       "ねぇねぇ、ざぁこって言われて嬉しいんでしょ？♡",
       "nee nee, zaa-ko tte iwarete ureshii n desho?♡",
       "呐呐，被叫杂鱼其实很开心吧？♡", "凑近逗弄"),
    _l("ja-zako-10", "ja", "zako", 1,
       "ざぁこ♡ ざぁこ♡ って、あたししか言ってないのに、泣かないでね♡",
       "zaa-ko♡ zaa-ko♡ tte, atashi shika ittenai no ni, nakanaide ne♡",
       "杂鱼♡ 杂鱼♡ 明明只有我在说，别哭哦♡", "假装无辜"),
    _l("ja-zako-11", "ja", "zako", 3,
       "おにーさんの実力、ざぁこ指標で測ったら、計測不能♡",
       "onii-san no jitsuryoku, zaa-ko shihyou de hakattara, keisoku funou♡",
       "哥哥的实力，用杂鱼指标来测的话，无法测量♡", "一本正经地损"),
    _l("ja-zako-12", "ja", "zako", 2,
       "強がってる声、ちょっと震えてるよ？ ざぁこ♡",
       "tsuyogatteru koe, chotto furueteru yo? zaa-ko♡",
       "逞强的声音，有点在抖哦？杂鱼♡", "发现破绽"),
    _l("ja-zako-13", "ja", "zako", 2,
       "へぇ〜、その装備でその結果？ ざぁこ♡",
       "hee~, sono soubi de sono kekka? zaa-ko♡",
       "诶～，那身装备就这结果？杂鱼♡", "拖长音"),
    _l("ja-zako-14", "ja", "zako", 2,
       "あたしに勝つ気でいたの？ 可愛いこと言うね、ざぁこ♡",
       "atashi ni katsu ki de ita no? kawaii koto iu ne, zaa-ko♡",
       "你还想着赢我？说得真可爱呢，杂鱼♡", "轻蔑又亲昵"),

    # clumsy
    _l("ja-clumsy-01", "ja", "clumsy", 1,
       "あちゃ〜、また失敗？ ドジっ子かな？♡",
       "acha~, mata shippai? dojikko kana?♡",
       "哎呀～又失败了？你是冒失鬼吗？♡", "假装关心"),
    _l("ja-clumsy-02", "ja", "clumsy", 2,
       "へたくそ♡ 見てられないよ〜",
       "hetakuso♡ miterarenai yo~",
       "太菜了♡ 看不下去了～", "嫌弃"),
    _l("ja-clumsy-03", "ja", "clumsy", 2,
       "うわ、今のミス？ 天才かと思ったのに♡",
       "uwa, ima no misu? tensai ka to omotta no ni♡",
       "哇，刚才那是失误？我还以为是天才呢♡", "故作惊讶"),
    _l("ja-clumsy-04", "ja", "clumsy", 2,
       "手が滑ったの？ それとも元から下手？♡",
       "te ga subertta no? soretomo moto kara heta?♡",
       "手滑了？还是本来就菜？♡", "歪头"),
    _l("ja-clumsy-05", "ja", "clumsy", 3,
       "おにーさん、それ操作じゃなくて事故だよ♡",
       "onii-san, sore sousa ja nakute jiko da yo♡",
       "哥哥，那不是操作，是事故哦♡", "坏笑"),
    _l("ja-clumsy-06", "ja", "clumsy", 1,
       "ドジドジ〜♡ あたしがやってあげようか？ 断るけど♡",
       "doji-doji~♡ atashi ga yatte ageyou ka? kotowaru kedo♡",
       "笨手笨脚～♡ 要我帮你吗？不过我拒绝♡", "逗弄"),
    _l("ja-clumsy-07", "ja", "clumsy", 2,
       "あはっ、今の失敗、録画しとけばよかった♡",
       "aha, ima no shippai, roku ga shite okeba yokatta♡",
       "啊哈，刚才的失败，真该录下来♡", "幸灾乐祸"),
    _l("ja-clumsy-08", "ja", "clumsy", 3,
       "今の失敗、三回目だよ？ 学習しないね、ドジっ子♡",
       "ima no shippai, sankai-me da yo? gakushuu shinai ne, dojikko♡",
       "刚才的失败，第三次了哦？完全不长记性呢，冒失鬼♡", "叹气"),
    _l("ja-clumsy-09", "ja", "clumsy", 2,
       "大丈夫？ って聞いたけど、大丈夫じゃないよね、へたくそ♡",
       "daijoubu? tte kiita kedo, daijoubu ja nai yo ne, hetakuso♡",
       "我问了「没事吧？」，但其实有事吧，菜鸟♡", "假装体贴"),
    _l("ja-clumsy-10", "ja", "clumsy", 1,
       "おにーさんの手、飾り？♡",
       "onii-san no te, kazari?♡",
       "哥哥的手，是摆设吗？♡", "天真地问"),
    _l("ja-clumsy-11", "ja", "clumsy", 2,
       "また転んだの？ 足、ついてる？♡",
       "mata koronda no? ashi, tsuiteru?♡",
       "又摔了？你的腿还长在身上吗？♡", "憋笑"),

    # slow
    _l("ja-slow-01", "ja", "slow", 1,
       "のろのろ〜♡ カタツムリさんかな？♡",
       "noro-noro~♡ katatsumuri-san kana?♡",
       "慢吞吞～♡ 是蜗牛先生吗？♡", "唱歌一样的调子"),
    _l("ja-slow-02", "ja", "slow", 2,
       "まだ？ あたし、もう三回くらい待ったよ？♡",
       "mada? atashi, mou sankai kurai matta yo?♡",
       "还没好？我都等了三轮了哦？♡", "不耐烦"),
    _l("ja-slow-03", "ja", "slow", 2,
       "おそ〜い♡ 反応速度、猫以下だね♡",
       "oso~i♡ hannou sokudo, neko ika da ne♡",
       "好慢～♡ 反应速度比猫还慢呢♡", "拖长音"),
    _l("ja-slow-04", "ja", "slow", 2,
       "え、今から動くの？ 遅くない？♡",
       "e, ima kara ugoku no? osokunai?♡",
       "诶，现在才动？不慢吗？♡", "无语"),
    _l("ja-slow-05", "ja", "slow", 1,
       "おにーさんが動くまで、あたし眠くなっちゃう♡",
       "onii-san ga ugoku made, atashi nemuku nacchau♡",
       "等到哥哥动起来，我都要睡着了♡", "打哈欠"),
    _l("ja-slow-06", "ja", "slow", 2,
       "のろまさん、置いてくよ〜♡",
       "noroma-san, oiteku yo~♡",
       "慢吞吞先生，我先走咯～♡", "挥手"),
    _l("ja-slow-07", "ja", "slow", 2,
       "待ってる間に、あたしの毛づくろい終わっちゃった♡",
       "matteru aida ni, atashi no kezukuroi owacchatta♡",
       "等着的时候，我都梳完毛了♡", "懒洋洋"),
    _l("ja-slow-08", "ja", "slow", 3,
       "おにーさんの「ちょっと待って」、長すぎ♡",
       "onii-san no 'chotto matte', nagasugi♡",
       "哥哥的「等一下」，也太久了吧♡", "叉腰"),
    _l("ja-slow-09", "ja", "slow", 2,
       "反応遅すぎて、置き手紙してきたよ♡",
       "hannou ososugite, okitegami shite kita yo♡",
       "反应太慢了，我都留好字条了♡", "无奈"),

    # lose
    _l("ja-lose-01", "ja", "lose", 1,
       "あれれ？ 負けちゃったの？ ざぁこ♡",
       "arere? makechatta no? zaa-ko♡",
       "咦咦？输了？杂鱼♡", "假装才发现"),
    _l("ja-lose-02", "ja", "lose", 2,
       "負けた言い訳、聞くだけ聞いてあげる♡ はい、ざぁこ♡",
       "maketa iiwake, kiku dake kiite ageru♡ hai, zaa-ko♡",
       "输了的借口，我就听听♡ 好了，杂鱼♡", "敷衍"),
    _l("ja-lose-03", "ja", "lose", 2,
       "うわ〜、ボロ負け♡ 泣かないでね？♡",
       "uwa~, boro make♡ nakanaide ne?♡",
       "哇～惨败♡ 别哭哦？♡", "看热闹"),
    _l("ja-lose-04", "ja", "lose", 2,
       "次は勝てるといいね♡ あたしが相手じゃ無理だけど♡",
       "tsugi wa kateru to ii ne♡ atashi ga aite ja muri dakedo♡",
       "下次能赢就好了♡ 虽然对手是我的话没戏♡", "笑眯眯补刀"),
    _l("ja-lose-05", "ja", "lose", 1,
       "はいはい、負けは負け♡ ざぁこ♡",
       "hai hai, make wa make♡ zaa-ko♡",
       "是是，输了就是输了♡ 杂鱼♡", "拍拍头"),
    _l("ja-lose-06", "ja", "lose", 2,
       "おにーさんの負け顔、ちょっと好きかも♡",
       "onii-san no makegao, chotto suki kamo♡",
       "哥哥输掉的表情，我可能有点喜欢♡", "坏心眼"),
    _l("ja-lose-07", "ja", "lose", 3,
       "負け続けるのも才能だね♡ ざぁこ♡",
       "make-tsuzukeru no mo sainou da ne♡ zaa-ko♡",
       "能一直输也是一种才能呢♡ 杂鱼♡", "感叹"),
    _l("ja-lose-08", "ja", "lose", 2,
       "その悔しそうな顔、もっと見せて♡ ざぁこ♡",
       "sono kuyashisou na kao, motto misete♡ zaa-ko♡",
       "那张不甘心的脸，再让我看看♡ 杂鱼♡", "凑近"),
    _l("ja-lose-09", "ja", "lose", 1,
       "大丈夫、次もどうせ負けるよ♡",
       "daijoubu, tsugi mo douse makeru yo♡",
       "没关系，下次反正也会输的♡", "温柔地扎心"),

    # idle — the "猫娘还没到" corner
    _l("ja-idle-01", "ja", "idle", 1,
       "まだ猫娘が来ないの？ ざぁこ♡ 待つしかないね♡",
       "mada nekomusume ga konai no? zaa-ko♡ matsu shika nai ne♡",
       "猫娘还没来？杂鱼♡ 只能等着呢♡", "托腮"),
    _l("ja-idle-02", "ja", "idle", 2,
       "あたしが来るまで、ひとりで頑張ってたの？ えらいけど、ざぁこ♡",
       "atashi ga kuru made, hitori de ganbatteta no? erai kedo, zaa-ko♡",
       "在我来之前，你一个人努力了？了不起，不过杂鱼♡", "摸摸头"),
    _l("ja-idle-03", "ja", "idle", 2,
       "呼んだ？ 呼ばなくても来たけど、遅かったのはおにーさんだよ♡",
       "yonda? yobanakute mo kita kedo, osokatta no wa onii-san da yo♡",
       "叫我了吗？没叫我也来了，不过迟到的是哥哥哦♡", "先发制人"),
    _l("ja-idle-04", "ja", "idle", 1,
       "まだかなまだかな〜♡ 待ちきれないのは、ざぁこの証拠♡",
       "mada kana mada kana~♡ machikirenai no wa, zaa-ko no shouko♡",
       "还没来吗还没来吗～♡ 等不及就是杂鱼的证据♡", "晃来晃去"),
    _l("ja-idle-05", "ja", "idle", 2,
       "猫娘がいない間、ちゃんと大人しくしてた？♡ えらいえらい、ざぁこ♡",
       "nekomusume ga inai aida, chanto otonashiku shiteta?♡ erai erai, zaa-ko♡",
       "猫娘不在的时候，有乖乖的吗？♡ 真乖真乖，杂鱼♡", "哄小孩"),
    _l("ja-idle-06", "ja", "idle", 2,
       "あ、来た来た♡ ……って、おにーさん、そんな顔で待ってたの？♡",
       "a, kita kita♡ ... tte, onii-san, sonna kao de matteta no?♡",
       "啊，来了来了♡ ……话说，哥哥你就用那种表情等着？♡", "突然出现"),
    _l("ja-idle-07", "ja", "idle", 2,
       "まだ到着してないのに、もう負けてるの？ ざぁこ♡",
       "mada touchaku shitenai no ni, mou maketeru no? zaa-ko♡",
       "还没到呢，就已经输了？杂鱼♡", "不敢相信"),
    _l("ja-idle-08", "ja", "idle", 3,
       "猫娘が来るまで、あたしが代わりに罵ってあげる♡ 感謝して、ざぁこ♡",
       "nekomusume ga kuru made, atashi ga kawari ni nonoshitte ageru♡ kansha shite, zaa-ko♡",
       "猫娘来之前，我替她骂你♡ 感恩吧，杂鱼♡", "大发慈悲"),
    _l("ja-idle-09", "ja", "idle", 1,
       "まだ到着してないって、もう知ってるよ♡ おにーさん、寂しがりすぎ♡",
       "mada touchaku shitenai tte, mou shitteru yo♡ onii-san, sabishigarisugi♡",
       "还没到这件事，我早就知道了♡ 哥哥，你也太怕寂寞了♡", "无奈"),
    _l("ja-idle-10", "ja", "idle", 2,
       "あたしがいないと何もできないの？ ざぁこ♡ でも、ちょっと嬉しい♡",
       "atashi ga inai to nanimo dekinai no? zaa-ko♡ demo, chotto ureshii♡",
       "我不在就什么都做不了？杂鱼♡ 不过，有点开心♡", "嘴硬"),

    # clingy
    _l("ja-clingy-01", "ja", "clingy", 1,
       "ねぇ、あたしのこと見てる？ 見てないと、ざぁこ♡って言うよ？♡",
       "nee, atashi no koto miteru? mitenai to, zaa-ko♡ tte iu yo?♡",
       "呐，有在看我吗？不看的话，我就说杂鱼哦？♡", "凑近"),
    _l("ja-clingy-02", "ja", "clingy", 1,
       "かまってかまって〜♡ ほら、ざぁこ♡",
       "kamatte kamatte~♡ hora, zaa-ko♡",
       "理我理我～♡ 来，杂鱼♡", "黏人"),
    _l("ja-clingy-03", "ja", "clingy", 2,
       "おにーさん、あたしの声聞こえてる？♡ 返事しないと、ざぁこ♡",
       "onii-san, atashi no koe kikoeteru?♡ henji shinai to, zaa-ko♡",
       "哥哥，听得到我的声音吗？♡ 不回答的话，杂鱼♡", "戳一戳"),
    _l("ja-clingy-04", "ja", "clingy", 1,
       "ちょっと寂しいんだから、早く来てよ♡ ……ざぁこ♡",
       "chotto sabishii n da kara, hayaku kite yo♡ ... zaa-ko♡",
       "我有点寂寞，快点来嘛♡ ……杂鱼♡", "小声嘟囔"),
    _l("ja-clingy-05", "ja", "clingy", 2,
       "あたしより他のこと見てるの？ いい度胸だね、ざぁこ♡",
       "atashi yori hoka no koto miteru no? ii dokyou da ne, zaa-ko♡",
       "在看别的东西而不是我？胆子不小呢，杂鱼♡", "眯眼"),
    _l("ja-clingy-06", "ja", "clingy", 2,
       "構ってくれないなら、ずっとざぁこって呼ぶからね♡",
       "kamatte kurenai nara, zutto zaa-ko tte yobu kara ne♡",
       "不理我的话，我就一直叫你杂鱼哦♡", "威胁式撒娇"),
    _l("ja-clingy-07", "ja", "clingy", 2,
       "あたしを放置すると、呪っちゃうからね♡ ざぁこ♡",
       "atashi o houchi suru to, norocchau kara ne♡ zaa-ko♡",
       "把我放着不管的话，我会诅咒你哦♡ 杂鱼♡", "坏笑"),
    _l("ja-clingy-08", "ja", "clingy", 1,
       "ねぇ、一回だけでもいいから、ざぁこ♡って言われてみて♡",
       "nee, ikkai dake demo ii kara, zaa-ko♡ tte iwarete mite♡",
       "呐，就一次也好，试试被叫杂鱼嘛♡", "怂恿"),

    # praise
    _l("ja-praise-01", "ja", "praise", 1,
       "ふん、まあまあじゃん♡ ……ざぁこにしては、ね♡",
       "fun, maa-maa jan♡ ... zaa-ko ni shite wa, ne♡",
       "哼，还行嘛♡ ……对杂鱼来说的话♡", "傲娇"),
    _l("ja-praise-02", "ja", "praise", 1,
       "できたの？ えらいえらい♡ でも、あたしの方がえらい♡",
       "dekita no? erai erai♡ demo, atashi no hou ga erai♡",
       "做到了？真棒真棒♡ 但我更棒♡", "拍手"),
    _l("ja-praise-03", "ja", "praise", 2,
       "今のは褒めてないよ？ 勘違いしないで、ざぁこ♡",
       "ima no wa hometenai yo? kanchigai shinaide, zaa-ko♡",
       "刚才可不是在夸你哦？别误会，杂鱼♡", "别扭"),
    _l("ja-praise-04", "ja", "praise", 1,
       "よくできました♡ ……って、調子に乗らないでよね、ざぁこ♡",
       "yoku dekimashita♡ ... tte, choushi ni noranaide yo ne, zaa-ko♡",
       "做得很好♡ ……不过，别得意忘形哦，杂鱼♡", "先夸后损"),
    _l("ja-praise-05", "ja", "praise", 1,
       "うんうん、その調子♡ でも油断したら、ざぁこ♡",
       "un un, sono choushi♡ demo yudan shitara, zaa-ko♡",
       "嗯嗯，就这样♡ 但一松懈，就是杂鱼♡", "点头"),
    _l("ja-praise-06", "ja", "praise", 2,
       "おにーさん、今日ちょっとかっこいいかも♡ ……気のせいかも♡",
       "onii-san, kyou chotto kakkoii kamo♡ ... ki no sei kamo♡",
       "哥哥，今天可能有点帅♡ ……也可能是错觉♡", "别过脸"),
    _l("ja-praise-07", "ja", "praise", 1,
       "よくやったね♡ ほら、頭なでてあげる♡ ……ざぁこ♡",
       "yoku yatta ne♡ hora, atama nadete ageru♡ ... zaa-ko♡",
       "做得不错♡ 来，摸摸头♡ ……杂鱼♡", "摸头"),
    _l("ja-praise-08", "ja", "praise", 2,
       "今のは、あたしの教えが良かっただけ♡ おにーさんは、ざぁこ♡",
       "ima no wa, atashi no oshie ga yokatta dake♡ onii-san wa, zaa-ko♡",
       "刚才只是我教得好♡ 哥哥还是杂鱼♡", "抢功"),
    _l("ja-praise-09", "ja", "praise", 1,
       "まぐれでしょ？ 次もできたら、ちょっと見直す♡",
       "magure desho? tsugi mo dekitara, chotto minaosu♡",
       "是碰巧的吧？下次也能做到的话，我就稍微对你改观♡", "嘴硬"),

    # ---------------------------------------------------------------- Chinese
    _l("zh-zako-01", "zh", "zako", 1, "杂鱼♡ 杂鱼♡", "", "杂鱼♡ 杂鱼♡", "轻飘飘地拖长音"),
    _l("zh-zako-02", "zh", "zako", 2, "诶～？这就是你的实力？杂鱼♡", "", "诶～？这就是你的实力？杂鱼♡", "假装惊讶"),
    _l("zh-zako-03", "zh", "zako", 2, "连这个都做不到，杂鱼♡", "", "连这个都做不到，杂鱼♡", "歪头"),
    _l("zh-zako-04", "zh", "zako", 2, "你弱得好可爱哦，杂鱼♡", "", "你弱得好可爱哦，杂鱼♡", "笑眯眯"),
    _l("zh-zako-05", "zh", "zako", 1, "装得很努力，可惜还是杂鱼♡", "", "装得很努力，可惜还是杂鱼♡", "拍拍头"),
    _l("zh-zako-06", "zh", "zako", 2, "这点程度就满足了？杂鱼♡", "", "这点程度就满足了？杂鱼♡", "冷淡补刀"),
    _l("zh-zako-07", "zh", "zako", 2, "被叫杂鱼，其实很开心吧？♡", "", "被叫杂鱼，其实很开心吧？♡", "凑近逗弄"),

    _l("zh-clumsy-01", "zh", "clumsy", 1, "哎呀，又失误了？♡", "", "哎呀，又失误了？♡", "假装关心"),
    _l("zh-clumsy-02", "zh", "clumsy", 2, "手滑？还是本来就菜？♡", "", "手滑？还是本来就菜？♡", "歪头"),
    _l("zh-clumsy-03", "zh", "clumsy", 2, "刚才那不是操作，是事故吧♡", "", "刚才那不是操作，是事故吧♡", "坏笑"),
    _l("zh-clumsy-04", "zh", "clumsy", 1, "笨手笨脚～♡", "", "笨手笨脚～♡", "拖长音"),
    _l("zh-clumsy-05", "zh", "clumsy", 3, "这都第三次了，还是学不会呢♡", "", "这都第三次了，还是学不会呢♡", "叹气"),

    _l("zh-slow-01", "zh", "slow", 1, "磨磨蹭蹭～♡ 蜗牛先生吗？♡", "", "磨磨蹭蹭～♡ 蜗牛先生吗？♡", "唱歌一样"),
    _l("zh-slow-02", "zh", "slow", 2, "还没好？我都等三轮了♡", "", "还没好？我都等三轮了♡", "不耐烦"),
    _l("zh-slow-03", "zh", "slow", 2, "反应好慢，比猫还慢♡", "", "反应好慢，比猫还慢♡", "拖长音"),
    _l("zh-slow-04", "zh", "slow", 1, "等你动起来，我都要睡着了♡", "", "等你动起来，我都要睡着了♡", "打哈欠"),

    _l("zh-lose-01", "zh", "lose", 1, "诶诶？输了？杂鱼♡", "", "诶诶？输了？杂鱼♡", "假装才发现"),
    _l("zh-lose-02", "zh", "lose", 2, "输了就别找借口啦♡", "", "输了就别找借口啦♡", "敷衍"),
    _l("zh-lose-03", "zh", "lose", 1, "输得真惨呢，别哭哦♡", "", "输得真惨呢，别哭哦♡", "看热闹"),
    _l("zh-lose-04", "zh", "lose", 2, "下次会赢的……才怪♡", "", "下次会赢的……才怪♡", "坏心眼"),

    _l("zh-idle-01", "zh", "idle", 1, "猫娘还没到？杂鱼先自己玩吧♡", "", "猫娘还没到？杂鱼先自己玩吧♡", "托腮"),
    _l("zh-idle-02", "zh", "idle", 2, "在猫娘来之前，你就乖乖等着吧♡", "", "在猫娘来之前，你就乖乖等着吧♡", "命令式撒娇"),
    _l("zh-idle-03", "zh", "idle", 2, "还没到？等不及的样子，真像杂鱼♡", "", "还没到？等不及的样子，真像杂鱼♡", "坏笑"),
    _l("zh-idle-04", "zh", "idle", 1, "猫娘不在，你一个人就不行了吗？♡", "", "猫娘不在，你一个人就不行了吗？♡", "假装担心"),

    _l("zh-clingy-01", "zh", "clingy", 1, "喂，有在看我吗？不看的话就说你杂鱼哦♡", "", "喂，有在看我吗？不看的话就说你杂鱼哦♡", "凑近"),
    _l("zh-clingy-02", "zh", "clingy", 1, "理理我嘛～♡ 杂鱼♡", "", "理理我嘛～♡ 杂鱼♡", "黏人"),
    _l("zh-clingy-03", "zh", "clingy", 2, "在看别的东西？胆子不小呢，杂鱼♡", "", "在看别的东西？胆子不小呢，杂鱼♡", "眯眼"),

    _l("zh-praise-01", "zh", "praise", 1, "哼，还行嘛♡ ……对杂鱼来说♡", "", "哼，还行嘛♡ ……对杂鱼来说♡", "傲娇"),
    _l("zh-praise-02", "zh", "praise", 1, "做到了？真棒真棒♡ 但我更棒♡", "", "做到了？真棒真棒♡ 但我更棒♡", "拍手"),
    _l("zh-praise-03", "zh", "praise", 2, "刚才可不是夸你，别误会，杂鱼♡", "", "刚才可不是夸你，别误会，杂鱼♡", "别扭"),
    _l("zh-praise-04", "zh", "praise", 1, "做得不错♡ 但别得意，杂鱼♡", "", "做得不错♡ 但别得意，杂鱼♡", "先夸后损"),

    # ---------------------------------------------------------------- English
    _l("en-zako-01", "en", "zako", 1, "Ehh~? That's all, zako♡", "", "诶～？就这？杂鱼♡", "假装惊讶"),
    _l("en-zako-02", "en", "zako", 1, "Zako♡ zako♡", "", "杂鱼♡ 杂鱼♡", "轻飘飘"),
    _l("en-zako-03", "en", "zako", 2, "You're weaker than you look, zako♡", "", "你比看起来还弱，杂鱼♡", "得意"),
    _l("en-zako-04", "en", "zako", 2, "All that effort for this? Zako♡", "", "努力了半天就这？杂鱼♡", "失望"),
    _l("en-zako-05", "en", "zako", 2, "Aww, is that your best? Zako♡", "", "哎呀，那就是你的全力？杂鱼♡", "假装心疼"),
    _l("en-zako-06", "en", "zako", 3, "Cute. You actually thought you had a chance?♡", "", "真可爱，你居然觉得自己有机会？♡", "轻蔑"),

    _l("en-clumsy-01", "en", "clumsy", 1, "Oops~ another miss? Clumsy much?♡", "", "哎呀～又失误了？这么笨手笨脚？♡", "假装关心"),
    _l("en-clumsy-02", "en", "clumsy", 2, "Was that a misclick, or just skill?♡", "", "那是点错了，还是你的真实水平？♡", "歪头"),
    _l("en-clumsy-03", "en", "clumsy", 2, "That wasn't a play, that was an accident♡", "", "那可不是操作，是事故♡", "坏笑"),
    _l("en-clumsy-04", "en", "clumsy", 2, "You're kind of hopeless, aren't you?♡", "", "你还真是没救呢♡", "叹气"),

    _l("en-slow-01", "en", "slow", 1, "Slowpoke~♡", "", "慢吞吞～♡", "拖长音"),
    _l("en-slow-02", "en", "slow", 2, "Still not done? I've been waiting forever♡", "", "还没好？我都等半天了♡", "不耐烦"),
    _l("en-slow-03", "en", "slow", 2, "Your reaction time is below cat-level♡", "", "你的反应速度比猫还慢♡", "得意"),
    _l("en-slow-04", "en", "slow", 1, "I'm falling asleep waiting for you♡", "", "等你等到我都困了♡", "打哈欠"),

    _l("en-lose-01", "en", "lose", 1, "Aww, you lost? Zako♡", "", "哎呀，你输了？杂鱼♡", "假装心疼"),
    _l("en-lose-02", "en", "lose", 2, "No excuses~ you lost♡", "", "别找借口～你输了♡", "得意"),
    _l("en-lose-03", "en", "lose", 2, "Don't cry. It's just a game... and you're just zako♡", "", "别哭，只是游戏而已……而你只是杂鱼♡", "温柔补刀"),

    _l("en-idle-01", "en", "idle", 1, "The catgirl isn't here yet? What a zako♡", "", "猫娘还没到？真是个杂鱼♡", "托腮"),
    _l("en-idle-02", "en", "idle", 1, "Waiting for me? How cute, zako♡", "", "在等我？真可爱，杂鱼♡", "凑近"),
    _l("en-idle-03", "en", "idle", 2, "Can't do anything without me? Pathetic~♡", "", "没有我就什么都做不了？真没用～♡", "坏笑"),

    _l("en-clingy-01", "en", "clingy", 1, "Hey, look at me. Or I'll call you zako♡", "", "喂，看着我。不然我就叫你杂鱼哦♡", "凑近"),
    _l("en-clingy-02", "en", "clingy", 1, "Pay attention to me~♡", "", "多关注我一点嘛～♡", "黏人"),

    _l("en-praise-01", "en", "praise", 1, "Hmph, not bad♡ ...for a zako♡", "", "哼，还不错♡ ……对杂鱼来说♡", "傲娇"),
    _l("en-praise-02", "en", "praise", 2, "You did it? Good boy~♡ Still zako♡", "", "做到了？真乖～♡ 但还是杂鱼♡", "先夸后损"),

    # ---------------------------------------------------------------- Korean
    _l("ko-zako-01", "ko", "zako", 1, "에~? 이게 전부야? 자코♡", "", "诶～？就这？杂鱼♡", "假装惊讶"),
    _l("ko-zako-02", "ko", "zako", 1, "자코♡ 자코♡", "", "杂鱼♡ 杂鱼♡", "轻飘飘"),
    _l("ko-zako-03", "ko", "zako", 2, "이것도 못 해? 자코♡", "", "连这个都做不到？杂鱼♡", "歪头"),
    _l("ko-zako-04", "ko", "zako", 2, "힘들어 보여도 결국 자코네♡", "", "看起来挺努力，结果还是杂鱼呢♡", "得意"),
    _l("ko-zako-05", "ko", "zako", 2, "그 정도로 만족해? 자코♡", "", "就这点程度就满足？杂鱼♡", "冷淡"),

    _l("ko-clumsy-01", "ko", "clumsy", 1, "또 실수야?♡", "", "又失误了？♡", "假装关心"),
    _l("ko-clumsy-02", "ko", "clumsy", 2, "방금 그거 실수야, 실력이야?♡", "", "刚才那是失误，还是实力？♡", "歪头"),
    _l("ko-clumsy-03", "ko", "clumsy", 1, "덤벙대긴~♡", "", "真是笨手笨脚～♡", "拖长音"),

    _l("ko-slow-01", "ko", "slow", 1, "느려~♡ 달팽이야?♡", "", "好慢～♡ 是蜗牛吗？♡", "拖长音"),
    _l("ko-slow-02", "ko", "slow", 2, "아직도? 나 세 번이나 기다렸어♡", "", "还没好？我都等三次了♡", "不耐烦"),
    _l("ko-slow-03", "ko", "slow", 2, "반응 속도가 고양이보다 느려♡", "", "反应速度比猫还慢♡", "得意"),

    _l("ko-lose-01", "ko", "lose", 1, "어? 졌어? 자코♡", "", "诶？输了？杂鱼♡", "假装才发现"),
    _l("ko-lose-02", "ko", "lose", 2, "변명하지 마~ 진 거야♡", "", "别找借口～你输了♡", "得意"),
    _l("ko-lose-03", "ko", "lose", 1, "울지 마, 다음에도 질 거니까♡", "", "别哭，反正下次也会输♡", "温柔补刀"),

    _l("ko-idle-01", "ko", "idle", 1, "고양이 아직 안 왔어? 자코♡", "", "猫娘还没来？杂鱼♡", "托腮"),
    _l("ko-idle-02", "ko", "idle", 1, "나 기다리는 거야? 귀여워, 자코♡", "", "在等我？真可爱，杂鱼♡", "凑近"),
    _l("ko-idle-03", "ko", "idle", 2, "나 없으면 아무것도 못 해?♡", "", "没有我就什么都做不了？♡", "坏笑"),

    _l("ko-clingy-01", "ko", "clingy", 1, "나 보고 있어? 안 보면 자코라고 할 거야♡", "", "在看我吗？不看的话我就叫你杂鱼哦♡", "凑近"),
    _l("ko-clingy-02", "ko", "clingy", 1, "관심 좀 줘~♡ 자코♡", "", "多关注我一点嘛～♡ 杂鱼♡", "黏人"),

    _l("ko-praise-01", "ko", "praise", 1, "흥, 나쁘지 않네♡ ...자코치고는♡", "", "哼，还不错♡ ……对杂鱼来说♡", "傲娇"),
    _l("ko-praise-02", "ko", "praise", 1, "잘했어♡ 근데 자코인 건 안 변해♡", "", "做得不错♡ 但杂鱼这点不会变♡", "先夸后损"),

    # ------------------------------------------------------------------
    # Intensity 4-5: same categories, sharper tone (still playful)
    # ------------------------------------------------------------------

    # Japanese (4-5)
    _l("ja-zako-15", "ja", "zako", 4, "おにーさんの戦績、ざぁこ図鑑に載せてあげる♡",
       "onii-san no senseki, zaa-ko zukan ni nosete ageru♡", "哥哥的战绩，帮你登进杂鱼图鉴♡", "一本正经地损"),
    _l("ja-zako-16", "ja", "zako", 5, "あたしに一勝もできないなんて、伝説のざぁこだね♡",
       "atashi ni isshou mo dekinai nante, densetsu no zaa-ko da ne♡", "连我一局都赢不了，真是传说中的杂鱼呢♡", "夸张地鼓掌"),
    _l("ja-clumsy-12", "ja", "clumsy", 4, "また壊したの？ おにーさん、破壊神かな？♡",
       "mata kowashita no? onii-san, hakushin kana?♡", "又弄坏了？哥哥是破坏神吗？♡", "假装震惊"),
    _l("ja-clumsy-13", "ja", "clumsy", 5, "触るもの全部壊してない？ そろそろ手袋しよっか、ざぁこ♡",
       "sawaru mono zenbu kowashitenai? sorosoro tebukuro shiyokka, zaa-ko♡", "碰什么坏什么吧？差不多该戴手套了，杂鱼♡", "坏心眼地建议"),
    _l("ja-slow-10", "ja", "slow", 4, "待ってる間にあたし、一個ゲームクリアできたよ？ ざぁこ♡",
       "matteru aida ni atashi, ikko geemu kuria dekita yo? zaa-ko♡", "等你的时候我都通关一个游戏了哦？杂鱼♡", "得意"),
    _l("ja-slow-11", "ja", "slow", 5, "おにーさんの反応速度、化石並みだね♡ ざぁこ♡",
       "onii-san no hannou sokudo, kaseki nami da ne♡ zaa-ko♡", "哥哥的反应速度跟化石差不多呢♡ 杂鱼♡", "感叹"),
    _l("ja-lose-10", "ja", "lose", 4, "負け続けてるけど、それ才能だよ？ ざぁこ♡",
       "make tsuzuketeru kedo, sore sainou da yo? zaa-ko♡", "一直在输，那也算才能哦？杂鱼♡", "半夸半损"),
    _l("ja-lose-11", "ja", "lose", 5, "連敗記録更新おめでとう♡ ざぁこ界のレジェンド♡",
       "renpai kiroku koushin omedetou♡ zaa-ko kai no rejendo♡", "恭喜连败纪录刷新♡ 杂鱼界的传说♡", "鼓掌庆贺"),
    _l("ja-idle-11", "ja", "idle", 4, "まだ来ないの？ もう先に寝ちゃうよ？ ざぁこ♡",
       "mada konai no? mou saki ni nechau yo? zaa-ko♡", "还不来？我先睡咯？杂鱼♡", "威胁要睡"),
    _l("ja-idle-12", "ja", "idle", 5, "待たせすぎ。おにーさん、伝説の遅刻魔？♡ ざぁこ♡",
       "matasesugi. onii-san, densetsu no chikokuma?♡ zaa-ko♡", "等太久了。哥哥是传说中的迟到魔？♡ 杂鱼♡", "叉腰"),
    _l("ja-clingy-09", "ja", "clingy", 4, "ねえ、まだあたしのこと見てくれるよね？♡ ざぁこ♡",
       "nee, mada atashi no koto mite kureru yo ne?♡ zaa-ko♡", "呐，你还会看我的吧？♡ 杂鱼♡", "不安地撒娇"),
    _l("ja-clingy-10", "ja", "clingy", 5, "無視するなら、ずーっとざぁこって言い続けるからね♡",
       "mushi suru nara, zuu-ttto zaa-ko tte iitsuzukeru kara ne♡", "敢无视我，我就一直叫你杂鱼哦♡", "不依不饶"),
    _l("ja-praise-10", "ja", "praise", 4, "やったじゃん♡ …でもあたしの方がすごいけど♡ ざぁこ♡",
       "yatta jan♡ ...demo atashi no hou ga sugoi kedo♡ zaa-ko♡", "做到了嘛♡ ……不过我更强就是了♡ 杂鱼♡", "嘴硬夸奖"),
    _l("ja-praise-11", "ja", "praise", 5, "よくできました♡ 伝説のざぁこから、普通のざぁこに昇格♡",
       "yoku dekimashita♡ densetsu no zaa-ko kara, futsuu no zaa-ko ni shoukaku♡", "做得很好♡ 从传说杂鱼升格为普通杂鱼♡", "颁奖"),

    # Chinese (4-5)
    _l("zh-zako-08", "zh", "zako", 4, "就这点水平也敢叫板？杂鱼♡", "", "就这点水平也敢叫板？杂鱼♡", "轻蔑"),
    _l("zh-zako-09", "zh", "zako", 5, "连我一根手指都赢不了，你是杂鱼界的传说吧♡", "", "连我一根手指都赢不了，你是杂鱼界的传说吧♡", "鼓掌"),
    _l("zh-clumsy-06", "zh", "clumsy", 4, "又弄坏了？你是破坏神吗杂鱼♡", "", "又弄坏了？你是破坏神吗杂鱼♡", "假装震惊"),
    _l("zh-clumsy-07", "zh", "clumsy", 5, "碰什么坏什么，建议你以后戴手套，杂鱼♡", "", "碰什么坏什么，建议你以后戴手套，杂鱼♡", "坏心眼地建议"),
    _l("zh-slow-05", "zh", "slow", 4, "等你的时候我都通关一个游戏了，杂鱼♡", "", "等你的时候我都通关一个游戏了，杂鱼♡", "得意"),
    _l("zh-slow-06", "zh", "slow", 5, "你的反应速度跟化石差不多呢，杂鱼♡", "", "你的反应速度跟化石差不多呢，杂鱼♡", "感叹"),
    _l("zh-lose-05", "zh", "lose", 4, "一直输也算一种才能哦，杂鱼♡", "", "一直输也算一种才能哦，杂鱼♡", "半夸半损"),
    _l("zh-lose-06", "zh", "lose", 5, "恭喜连败纪录刷新，杂鱼界的传说♡", "", "恭喜连败纪录刷新，杂鱼界的传说♡", "鼓掌庆贺"),
    _l("zh-idle-05", "zh", "idle", 4, "还不来？我先睡咯，杂鱼♡", "", "还不来？我先睡咯，杂鱼♡", "威胁要睡"),
    _l("zh-idle-06", "zh", "idle", 5, "等太久了，你是传说中的迟到魔吗杂鱼♡", "", "等太久了，你是传说中的迟到魔吗杂鱼♡", "叉腰"),
    _l("zh-clingy-04", "zh", "clingy", 4, "呐，你还会看我的吧？杂鱼♡", "", "呐，你还会看我的吧？杂鱼♡", "不安地撒娇"),
    _l("zh-clingy-05", "zh", "clingy", 5, "敢无视我，我就一直叫你杂鱼哦♡", "", "敢无视我，我就一直叫你杂鱼哦♡", "不依不饶"),
    _l("zh-praise-05", "zh", "praise", 4, "做到了嘛♡ 不过我更强就是了，杂鱼♡", "", "做到了嘛♡ 不过我更强就是了，杂鱼♡", "嘴硬夸奖"),
    _l("zh-praise-06", "zh", "praise", 5, "做得很好♡ 从传说杂鱼升格为普通杂鱼♡", "", "做得很好♡ 从传说杂鱼升格为普通杂鱼♡", "颁奖"),

    # English (4-5)
    _l("en-zako-07", "en", "zako", 4, "Full team and you still lost to me? Zako♡", "", "满编队伍还输给我？杂鱼♡", "轻蔑"),
    _l("en-zako-08", "en", "zako", 5, "Not a single win. A legendary zako♡", "", "一局都没赢，传说级杂鱼♡", "鼓掌"),
    _l("en-clumsy-05", "en", "clumsy", 4, "Broke it again? Are you the god of destruction, zako♡", "", "又弄坏了？你是破坏神吗杂鱼♡", "假装震惊"),
    _l("en-clumsy-06", "en", "clumsy", 5, "Everything you touch dies. Wear gloves, zako♡", "", "碰什么坏什么，戴手套吧杂鱼♡", "坏心眼地建议"),
    _l("en-slow-05", "en", "slow", 4, "I cleared a whole game while waiting for you, zako♡", "", "等你的时候我通关了一个游戏，杂鱼♡", "得意"),
    _l("en-slow-06", "en", "slow", 5, "Your reaction speed is basically fossil, zako♡", "", "你的反应速度基本是化石级，杂鱼♡", "感叹"),
    _l("en-lose-04", "en", "lose", 4, "Losing every single time is a talent too, zako♡", "", "每次都输也算一种才能，杂鱼♡", "半夸半损"),
    _l("en-lose-05", "en", "lose", 5, "Congrats on the new lose streak, legend of zako♡", "", "恭喜刷新连败纪录，杂鱼界的传说♡", "鼓掌庆贺"),
    _l("en-idle-04", "en", "idle", 4, "Still not here? I'm going to sleep, zako♡", "", "还不来？我先睡了，杂鱼♡", "威胁要睡"),
    _l("en-idle-05", "en", "idle", 5, "You're the legendary latecomer, zako♡", "", "你是传说中的迟到魔，杂鱼♡", "叉腰"),
    _l("en-clingy-03", "en", "clingy", 4, "Hey, you'll still look at me, right? Zako♡", "", "呐，你还会看我的吧？杂鱼♡", "不安地撒娇"),
    _l("en-clingy-04", "en", "clingy", 5, "Ignore me and I'll call you zako all day♡", "", "敢无视我，我就叫你一整天杂鱼♡", "不依不饶"),
    _l("en-praise-03", "en", "praise", 4, "You did it♡ ...I'm still better though, zako♡", "", "做到了♡ ……不过我更强，杂鱼♡", "嘴硬夸奖"),
    _l("en-praise-04", "en", "praise", 5, "Well done♡ Promoted from legendary zako to ordinary zako♡", "", "做得好♡ 从传说杂鱼升格为普通杂鱼♡", "颁奖"),

    # Korean (4-5)
    _l("ko-zako-06", "ko", "zako", 4, "풀파티로도 나한테 졌어? 자코♡", "", "满编队伍还输给我？杂鱼♡", "轻蔑"),
    _l("ko-zako-07", "ko", "zako", 5, "한 판도 못 이겼네, 전설의 자코♡", "", "一局都没赢，传说级杂鱼♡", "鼓掌"),
    _l("ko-clumsy-04", "ko", "clumsy", 4, "또 부쉈어? 파괴신이야, 자코♡", "", "又弄坏了？你是破坏神吗杂鱼♡", "假装震惊"),
    _l("ko-clumsy-05", "ko", "clumsy", 5, "만지는 건 다 망가뜨리네, 장갑 좀 껴, 자코♡", "", "碰什么坏什么，戴个手套吧杂鱼♡", "坏心眼地建议"),
    _l("ko-slow-04", "ko", "slow", 4, "기다리는 동안 나는 게임 하나 클리어했는데, 자코♡", "", "等你的时候我通关了一个游戏，杂鱼♡", "得意"),
    _l("ko-slow-05", "ko", "slow", 5, "반응 속도가 화석급이네, 자코♡", "", "反应速度是化石级的，杂鱼♡", "感叹"),
    _l("ko-lose-04", "ko", "lose", 4, "계속 지는 것도 재능이야, 자코♡", "", "一直输也算一种才能，杂鱼♡", "半夸半损"),
    _l("ko-lose-05", "ko", "lose", 5, "연패 기록 갱신 축하해, 자코계의 전설♡", "", "恭喜刷新连败纪录，杂鱼界的传说♡", "鼓掌庆贺"),
    _l("ko-idle-04", "ko", "idle", 4, "아직 안 와? 나 먼저 잘 거야, 자코♡", "", "还不来？我先睡了，杂鱼♡", "威胁要睡"),
    _l("ko-idle-05", "ko", "idle", 5, "전설의 지각왕이네, 자코♡", "", "真是传说中的迟到王，杂鱼♡", "叉腰"),
    _l("ko-clingy-03", "ko", "clingy", 4, "있잖아, 그래도 나 봐줄 거지? 자코♡", "", "呐，你还会看我的吧？杂鱼♡", "不安地撒娇"),
    _l("ko-clingy-04", "ko", "clingy", 5, "무시하면 하루 종일 자코라고 부를 거야♡", "", "敢无视我，我就叫你一整天杂鱼♡", "不依不饶"),
    _l("ko-praise-03", "ko", "praise", 4, "해냈네♡ 그래도 나보다는 약하지, 자코♡", "", "做到了♡ 不过还是比我弱，杂鱼♡", "嘴硬夸奖"),
    _l("ko-praise-04", "ko", "praise", 5, "잘했어♡ 전설의 자코에서 평범한 자코로 승격♡", "", "做得好♡ 从传说杂鱼升格为普通杂鱼♡", "颁奖"),

    # Korean (level 3 was missing)
    _l("ko-zako-08", "ko", "zako", 3, "이 정도면 나름 선방했네, 자코♡", "", "就这程度也算不错了，杂鱼♡", "半夸半损"),
    _l("ko-clumsy-06", "ko", "clumsy", 3, "손이 왜 이렇게 미끄러워, 자코♡", "", "手怎么这么滑，杂鱼♡", "吐槽"),
    _l("ko-idle-06", "ko", "idle", 3, "기다리다 지쳐서 내가 먼저 갈 뻔했잖아, 자코♡", "", "等到我差点先走，杂鱼♡", "抱怨"),
    _l("ko-lose-06", "ko", "lose", 3, "또 졌네, 이건 뭐 재능인가 싶어, 자코♡", "", "又输了，这都算才能了吧，杂鱼♡", "半夸半损"),

    # ------------------------------------------------------------------
    # Traditional Chinese (繁體中文)
    # ------------------------------------------------------------------
    _l("tw-zako-01", "tw", "zako", 3, "雜魚♡ 雜魚♡ 這樣就沒了？", "", "杂鱼♡ 杂鱼♡ 这样就没了？", "挑釁"),
    _l("tw-zako-02", "tw", "zako", 5, "連我阿嬤都比你強，雜魚♡ 要不要再練一下？", "", "连我奶奶都比你强，杂鱼♡ 要不要再练一下？", "誇張"),
    _l("tw-clumsy-01", "tw", "clumsy", 2, "又手滑了？雜魚的手真的不太行欸♡", "", "又手滑了？杂鱼的手真的不太行耶♡", "搖頭"),
    _l("tw-clumsy-02", "tw", "clumsy", 4, "這個也能弄壞？你是專業破壞王嗎，雜魚♡", "", "这个也能弄坏？你是专业破坏王吗，杂鱼♡", "假裝佩服"),
    _l("tw-slow-01", "tw", "slow", 1, "慢慢來沒關係～反正你就是慢♡", "", "慢慢来没关系～反正你就是慢♡", "溫柔補刀"),
    _l("tw-slow-02", "tw", "slow", 3, "快一點啦，等到花都謝了，雜魚♡", "", "快一点啦，等到花都谢了，杂鱼♡", "催促"),
    _l("tw-lose-01", "tw", "lose", 2, "輸了？唉，雜魚的日常♡", "", "输了？唉，杂鱼的日常♡", "嘆氣"),
    _l("tw-lose-02", "tw", "lose", 4, "輸成這樣還好意思說盡力了？雜魚♡", "", "输成这样还好意思说尽力了？杂鱼♡", "補刀"),
    _l("tw-idle-01", "tw", "idle", 1, "還沒到？那我先自己玩一下♡", "", "还没到？那我先自己玩一下♡", "裝不在意"),
    _l("tw-idle-02", "tw", "idle", 3, "等你好久喔，雜魚是不是又迷路了♡", "", "等你好久喔，杂鱼是不是又迷路了♡", "叉腰"),
    _l("tw-clingy-01", "tw", "clingy", 2, "理我一下嘛～雜魚♡", "", "理我一下嘛～杂鱼♡", "黏人"),
    _l("tw-clingy-02", "tw", "clingy", 5, "不理我？那我就罵到你理我為止，雜魚♡", "", "不理我？那我就骂到你理我为止，杂鱼♡", "不依不饒"),
    _l("tw-praise-01", "tw", "praise", 2, "哼，還不錯嘛♡ 不過還是雜魚♡", "", "哼，还不错嘛♡ 不过还是杂鱼♡", "傲嬌"),
    _l("tw-praise-02", "tw", "praise", 4, "做得好♡ 難得雜魚有像人的一天♡", "", "做得好♡ 难得杂鱼有像人的一天♡", "嘴硬誇獎"),

    # ------------------------------------------------------------------
    # Spanish (Español)
    # ------------------------------------------------------------------
    _l("es-zako-01", "es", "zako", 3, "¿Eso es todo? Zako♡", "", "就这？杂鱼♡", "挑釁"),
    _l("es-zako-02", "es", "zako", 5, "Ni mi gato te tiene miedo, zako♡", "", "连我的猫都不怕你，杂鱼♡", "誇張"),
    _l("es-clumsy-01", "es", "clumsy", 2, "Otra vez se te cayó, torpe♡", "", "又掉了，手笨♡", "搖頭"),
    _l("es-clumsy-02", "es", "clumsy", 4, "¿Rompiste eso también? Eres un desastre, zako♡", "", "那个也弄坏了？你真是灾难，杂鱼♡", "假裝佩服"),
    _l("es-slow-01", "es", "slow", 1, "Tranquilo, lento pero... bueno, lento♡", "", "慢慢来，稳但……好吧，就是慢♡", "溫柔補刀"),
    _l("es-slow-02", "es", "slow", 3, "¿Vas a terminar hoy? Qué lento, zako♡", "", "你今天能做完吗？好慢，杂鱼♡", "催促"),
    _l("es-lose-01", "es", "lose", 2, "Perdiste otra vez, zako♡", "", "又输了，杂鱼♡", "嘆氣"),
    _l("es-lose-02", "es", "lose", 4, "¿Perder así y decir que lo intentaste? Zako♡", "", "输成这样还说尽力了？杂鱼♡", "補刀"),
    _l("es-idle-01", "es", "idle", 1, "¿Todavía no llegas? Te espero♡", "", "还没到？我等你♡", "裝不在意"),
    _l("es-idle-02", "es", "idle", 3, "Llevo horas esperando, ¿te perdiste, zako♡?", "", "等了好几个小时，你迷路了吗杂鱼♡", "叉腰"),
    _l("es-clingy-01", "es", "clingy", 2, "Hazme caso un poquito, zako♡", "", "理我一下嘛，杂鱼♡", "黏人"),
    _l("es-clingy-02", "es", "clingy", 5, "Si me ignoras, te molesto hasta que me mires, zako♡", "", "敢无视我，我就闹到你看见我为止，杂鱼♡", "不依不饒"),
    _l("es-praise-01", "es", "praise", 2, "Hmm, no estuvo mal♡ ...para ser zako♡", "", "嗯，还不错♡ ……对杂鱼来说♡", "傲嬌"),
    _l("es-praise-02", "es", "praise", 4, "Bien hecho♡ Algún día tendrás talento, zako♡", "", "做得好♡ 总有一天你会有天赋的，杂鱼♡", "嘴硬誇獎"),

    # ------------------------------------------------------------------
    # French (Français)
    # ------------------------------------------------------------------
    _l("fr-zako-01", "fr", "zako", 3, "C'est tout ? Zako♡", "", "就这？杂鱼♡", "挑釁"),
    _l("fr-zako-02", "fr", "zako", 5, "Même mon chat est plus doué, zako♡", "", "连我的猫都更厉害，杂鱼♡", "誇張"),
    _l("fr-clumsy-01", "fr", "clumsy", 2, "Encore maladroit ? Zako♡", "", "又笨手笨脚了？杂鱼♡", "搖頭"),
    _l("fr-clumsy-02", "fr", "clumsy", 4, "Tu as encore cassé quelque chose ? Quel désastre, zako♡", "", "又弄坏东西了？真是灾难，杂鱼♡", "假裝佩服"),
    _l("fr-slow-01", "fr", "slow", 1, "Doucement, hein... tu es lent, c'est tout♡", "", "慢慢来嘛……你就是慢而已♡", "溫柔補刀"),
    _l("fr-slow-02", "fr", "slow", 3, "Tu comptes finir aujourd'hui ? Zako♡", "", "你打算今天做完吗？杂鱼♡", "催促"),
    _l("fr-lose-01", "fr", "lose", 2, "Tu as encore perdu, zako♡", "", "你又输了，杂鱼♡", "嘆氣"),
    _l("fr-lose-02", "fr", "lose", 4, "Perdre comme ça et dire que tu as essayé ? Zako♡", "", "输成这样还说努力过了？杂鱼♡", "補刀"),
    _l("fr-idle-01", "fr", "idle", 1, "Pas encore là ? Je t'attends♡", "", "还没到？我等你♡", "裝不在意"),
    _l("fr-idle-02", "fr", "idle", 3, "Ça fait une éternité... tu t'es perdu, zako♡ ?", "", "等了一辈子……你迷路了吗杂鱼♡", "叉腰"),
    _l("fr-clingy-01", "fr", "clingy", 2, "Occupe-toi un peu de moi, zako♡", "", "理我一下嘛，杂鱼♡", "黏人"),
    _l("fr-clingy-02", "fr", "clingy", 5, "Si tu m'ignores, je te harcèle jusqu'à ce que tu regardes, zako♡", "", "敢无视我，我就缠到你看着我为止，杂鱼♡", "不依不饒"),
    _l("fr-praise-01", "fr", "praise", 2, "Hmm, pas mal♡ ...pour un zako♡", "", "嗯，还不错♡ ……对杂鱼来说♡", "傲嬌"),
    _l("fr-praise-02", "fr", "praise", 4, "Bien joué♡ Un jour tu auras du talent, zako♡", "", "干得好♡ 总有一天你会有天赋的，杂鱼♡", "嘴硬誇獎"),

    # ------------------------------------------------------------------
    # German (Deutsch)
    # ------------------------------------------------------------------
    _l("de-zako-01", "de", "zako", 3, "Das war's schon? Zako♡", "", "就这？杂鱼♡", "挑釁"),
    _l("de-zako-02", "de", "zako", 5, "Selbst meine Katze ist stärker, zako♡", "", "连我的猫都比你强，杂鱼♡", "誇張"),
    _l("de-clumsy-01", "de", "clumsy", 2, "Schon wieder daneben? Tollpatsch♡", "", "又弄砸了？笨蛋♡", "搖頭"),
    _l("de-clumsy-02", "de", "clumsy", 4, "Du hast es wieder geschafft, etwas kaputtzumachen? Zako♡", "", "你又成功弄坏东西了？杂鱼♡", "假裝佩服"),
    _l("de-slow-01", "de", "slow", 1, "Ganz ruhig, langsam... du bist eben langsam♡", "", "慢慢来……你就是慢而已♡", "溫柔補刀"),
    _l("de-slow-02", "de", "slow", 3, "Wirst du heute noch fertig? Zako♡", "", "你今天能做完吗？杂鱼♡", "催促"),
    _l("de-lose-01", "de", "lose", 2, "Schon wieder verloren, zako♡", "", "又输了，杂鱼♡", "嘆氣"),
    _l("de-lose-02", "de", "lose", 4, "So verlieren und dann sagen, du hast es versucht? Zako♡", "", "输成这样还说努力过了？杂鱼♡", "補刀"),
    _l("de-idle-01", "de", "idle", 1, "Noch nicht da? Ich warte♡", "", "还没到？我等你♡", "裝不在意"),
    _l("de-idle-02", "de", "idle", 3, "Ich warte ewig... hast du dich verlaufen, zako♡?", "", "等了半天……你迷路了吗杂鱼♡", "叉腰"),
    _l("de-clingy-01", "de", "clingy", 2, "Kümmer dich mal um mich, zako♡", "", "理我一下嘛，杂鱼♡", "黏人"),
    _l("de-clingy-02", "de", "clingy", 5, "Wenn du mich ignorierst, nerve ich dich, bis du guckst, zako♡", "", "敢无视我，我就烦到你看着为止，杂鱼♡", "不依不饒"),
    _l("de-praise-01", "de", "praise", 2, "Hm, gar nicht schlecht♡ ...für einen Zako♡", "", "嗯，还不错♡ ……对杂鱼来说♡", "傲嬌"),
    _l("de-praise-02", "de", "praise", 4, "Gut gemacht♡ Vielleicht wirst du ja noch was, zako♡", "", "做得好♡ 也许你还有救，杂鱼♡", "嘴硬誇獎"),

    # ------------------------------------------------------------------
    # Russian (Русский)
    # ------------------------------------------------------------------
    _l("ru-zako-01", "ru", "zako", 3, "И это всё? Зако♡", "", "就这？杂鱼♡", "挑釁"),
    _l("ru-zako-02", "ru", "zako", 5, "Даже моя кошка сильнее, зако♡", "", "连我的猫都比你强，杂鱼♡", "誇張"),
    _l("ru-clumsy-01", "ru", "clumsy", 2, "Опять мимо? Неуклюжий♡", "", "又没中？手笨♡", "搖頭"),
    _l("ru-clumsy-02", "ru", "clumsy", 4, "Ты опять всё сломал? Зако♡", "", "你又把东西弄坏了？杂鱼♡", "假裝佩服"),
    _l("ru-slow-01", "ru", "slow", 1, "Тихо-тихо, ты просто медленный♡", "", "慢慢来，你只是慢而已♡", "溫柔補刀"),
    _l("ru-slow-02", "ru", "slow", 3, "Ты сегодня закончишь? Зако♡", "", "你今天能做完吗？杂鱼♡", "催促"),
    _l("ru-lose-01", "ru", "lose", 2, "Опять проиграл, зако♡", "", "又输了，杂鱼♡", "嘆氣"),
    _l("ru-lose-02", "ru", "lose", 4, "Так проиграть и сказать, что старался? Зако♡", "", "输成这样还说努力过了？杂鱼♡", "補刀"),
    _l("ru-idle-01", "ru", "idle", 1, "Ещё не пришёл? Я подожду♡", "", "还没来？我等等♡", "裝不在意"),
    _l("ru-idle-02", "ru", "idle", 3, "Жду целую вечность... ты заблудился, зако♡?", "", "等了半天……你迷路了吗杂鱼♡", "叉腰"),
    _l("ru-clingy-01", "ru", "clingy", 2, "Удели мне немного внимания, зако♡", "", "多关注我一点，杂鱼♡", "黏人"),
    _l("ru-clingy-02", "ru", "clingy", 5, "Будешь игнорировать — буду дразнить, пока не посмотришь, зако♡", "", "敢无视我，我就闹到你看着为止，杂鱼♡", "不依不饒"),
    _l("ru-praise-01", "ru", "praise", 2, "Хм, неплохо♡ ...для зако♡", "", "嗯，不错♡ ……对杂鱼来说♡", "傲嬌"),
    _l("ru-praise-02", "ru", "praise", 4, "Молодец♡ Может, из тебя ещё что-то выйдет, зако♡", "", "干得好♡ 也许你还有点前途，杂鱼♡", "嘴硬誇獎"),

    # ------------------------------------------------------------------
    # Thai (ไทย)
    # ------------------------------------------------------------------
    _l("th-zako-01", "th", "zako", 3, "แค่นี้เองเหรอ? ซาโกะ♡", "", "就这？杂鱼♡", "挑釁"),
    _l("th-zako-02", "th", "zako", 5, "แม้แต่แมวของฉันยังเก่งกว่าเลย ซาโกะ♡", "", "连我的猫都更厉害，杂鱼♡", "誇張"),
    _l("th-clumsy-01", "th", "clumsy", 2, "พลาดอีกแล้วเหรอ? ซุ่มซ่ามจัง♡", "", "又失误了？真笨手笨脚♡", "搖頭"),
    _l("th-clumsy-02", "th", "clumsy", 4, "ทำพังอีกแล้วเหรอ? ซาโกะ♡", "", "又弄坏了？杂鱼♡", "假裝佩服"),
    _l("th-slow-01", "th", "slow", 1, "ค่อย ๆ ก็ได้ แต่ช้าจริง ๆ นะ♡", "", "慢慢来也行，但你是真的慢♡", "溫柔補刀"),
    _l("th-slow-02", "th", "slow", 3, "จะเสร็จวันนี้ไหมเนี่ย ซาโกะ♡", "", "今天能做完吗，杂鱼♡", "催促"),
    _l("th-lose-01", "th", "lose", 2, "แพ้อีกแล้ว ซาโกะ♡", "", "又输了，杂鱼♡", "嘆氣"),
    _l("th-lose-02", "th", "lose", 4, "แพ้แบบนี้แล้วบอกว่าพยายามแล้วเหรอ? ซาโกะ♡", "", "输成这样还说努力过了？杂鱼♡", "補刀"),
    _l("th-idle-01", "th", "idle", 1, "ยังไม่มาอีกเหรอ? รออยู่นะ♡", "", "还没来吗？我等着哦♡", "裝不在意"),
    _l("th-idle-02", "th", "idle", 3, "รอนานมากแล้ว... หลงทางเหรอ ซาโกะ♡", "", "等好久了……你迷路了吗杂鱼♡", "叉腰"),
    _l("th-clingy-01", "th", "clingy", 2, "สนใจฉันหน่อยสิ ซาโกะ♡", "", "关注我一下嘛，杂鱼♡", "黏人"),
    _l("th-clingy-02", "th", "clingy", 5, "ถ้าไม่สนใจ ฉันจะกวนจนกว่าจะมอง ซาโกะ♡", "", "敢无视我，我就闹到你看着为止，杂鱼♡", "不依不饒"),
    _l("th-praise-01", "th", "praise", 2, "หืม ก็ไม่แย่นะ♡ ...สำหรับซาโกะ♡", "", "嗯，还不错♡ ……对杂鱼来说♡", "傲嬌"),
    _l("th-praise-02", "th", "praise", 4, "เก่งนี่♡ สักวันอาจจะเก่งจริงก็ได้ ซาโกะ♡", "", "厉害嘛♡ 也许总有一天会真的厉害，杂鱼♡", "嘴硬誇獎"),

    # ------------------------------------------------------------------
    # Vietnamese (Tiếng Việt)
    # ------------------------------------------------------------------
    _l("vi-zako-01", "vi", "zako", 3, "Chỉ có thế thôi à? Zako♡", "", "就这？杂鱼♡", "挑釁"),
    _l("vi-zako-02", "vi", "zako", 5, "Đến con mèo của tôi còn mạnh hơn, zako♡", "", "连我的猫都比你强，杂鱼♡", "誇張"),
    _l("vi-clumsy-01", "vi", "clumsy", 2, "Lại hụt nữa rồi, vụng về♡", "", "又失手了，真笨♡", "搖頭"),
    _l("vi-clumsy-02", "vi", "clumsy", 4, "Lại làm hỏng nữa à? Zako♡", "", "又弄坏了？杂鱼♡", "假裝佩服"),
    _l("vi-slow-01", "vi", "slow", 1, "Từ từ thôi, bạn chậm mà♡", "", "慢慢来，你本来就慢♡", "溫柔補刀"),
    _l("vi-slow-02", "vi", "slow", 3, "Hôm nay bạn xong nổi không thế, zako♡?", "", "今天你能做完吗，杂鱼♡", "催促"),
    _l("vi-lose-01", "vi", "lose", 2, "Lại thua rồi, zako♡", "", "又输了，杂鱼♡", "嘆氣"),
    _l("vi-lose-02", "vi", "lose", 4, "Thua như vậy mà bảo là đã cố hết sức? Zako♡", "", "输成这样还说尽力了？杂鱼♡", "補刀"),
    _l("vi-idle-01", "vi", "idle", 1, "Vẫn chưa đến à? Tôi đợi đây♡", "", "还没到吗？我等着♡", "裝不在意"),
    _l("vi-idle-02", "vi", "idle", 3, "Đợi cả ngày rồi... bạn lạc đường à, zako♡?", "", "等了一整天……你迷路了吗杂鱼♡", "叉腰"),
    _l("vi-clingy-01", "vi", "clingy", 2, "Để ý tôi một chút đi, zako♡", "", "关注我一下嘛，杂鱼♡", "黏人"),
    _l("vi-clingy-02", "vi", "clingy", 5, "Không để ý là tôi trêu đến khi bạn phải nhìn, zako♡", "", "敢无视我，我就闹到你看着为止，杂鱼♡", "不依不饒"),
    _l("vi-praise-01", "vi", "praise", 2, "Hừm, cũng không tệ♡ ...với một zako♡", "", "嗯，还不错♡ ……对杂鱼来说♡", "傲嬌"),
    _l("vi-praise-02", "vi", "praise", 4, "Giỏi đấy♡ Biết đâu sau này khá hơn, zako♡", "", "厉害嘛♡ 说不定以后会更好，杂鱼♡", "嘴硬誇獎"),

    # ------------------------------------------------------------------
    # Indonesian (Bahasa Indonesia)
    # ------------------------------------------------------------------
    _l("id-zako-01", "id", "zako", 3, "Cuma segitu? Zako♡", "", "就这？杂鱼♡", "挑釁"),
    _l("id-zako-02", "id", "zako", 5, "Bahkan kucingku lebih kuat, zako♡", "", "连我的猫都比你强，杂鱼♡", "誇張"),
    _l("id-clumsy-01", "id", "clumsy", 2, "Meleset lagi? Ceroboh♡", "", "又偏了？真马虎♡", "搖頭"),
    _l("id-clumsy-02", "id", "clumsy", 4, "Merusak lagi? Zako♡", "", "又弄坏了？杂鱼♡", "假裝佩服"),
    _l("id-slow-01", "id", "slow", 1, "Pelan-pelan saja, kamu memang lambat♡", "", "慢慢来，你本来就慢♡", "溫柔補刀"),
    _l("id-slow-02", "id", "slow", 3, "Selesai hari ini tidak, zako♡?", "", "今天能做完吗，杂鱼♡", "催促"),
    _l("id-lose-01", "id", "lose", 2, "Kalah lagi, zako♡", "", "又输了，杂鱼♡", "嘆氣"),
    _l("id-lose-02", "id", "lose", 4, "Kalah begitu lalu bilang sudah berusaha? Zako♡", "", "输成这样还说努力过了？杂鱼♡", "補刀"),
    _l("id-idle-01", "id", "idle", 1, "Belum datang? Aku tunggu♡", "", "还没来？我等着♡", "裝不在意"),
    _l("id-idle-02", "id", "idle", 3, "Menunggu lama sekali... kamu tersesat, zako♡?", "", "等了半天……你迷路了吗杂鱼♡", "叉腰"),
    _l("id-clingy-01", "id", "clingy", 2, "Perhatikan aku sedikit, zako♡", "", "关注我一下嘛，杂鱼♡", "黏人"),
    _l("id-clingy-02", "id", "clingy", 5, "Kalau diabaikan, aku akan mengganggu sampai kamu lihat, zako♡", "", "敢无视我，我就闹到你看着为止，杂鱼♡", "不依不饒"),
    _l("id-praise-01", "id", "praise", 2, "Hmm, lumayan♡ ...untuk zako♡", "", "嗯，还行♡ ……对杂鱼来说♡", "傲嬌"),
    _l("id-praise-02", "id", "praise", 4, "Bagus♡ Mungkin suatu hari kamu berguna, zako♡", "", "不错♡ 也许有一天你会有点用，杂鱼♡", "嘴硬誇獎"),

    # ------------------------------------------------------------------
    # Japanese: fill every category x intensity cell (the flagship language)
    # ------------------------------------------------------------------
    _l("ja-zako-17", "ja", "zako", 3, "おにーさんのその装備、ざぁこには勿体ないね♡",
       "onii-san no sono soubi, zaa-ko ni wa mottainai ne♡", "哥哥那身装备，给杂鱼太浪费了呢♡", "可惜地摇头"),
    _l("ja-zako-18", "ja", "zako", 4, "おにーさんって、負けるために生まれてきたの？♡ ざぁこ♡",
       "onii-san tte, makeru tame ni umarete kita no?♡ zaa-ko♡", "哥哥你是为了输才出生的吗？♡ 杂鱼♡", "好奇地歪头"),
    _l("ja-zako-19", "ja", "zako", 4, "あたしの名前、覚えてないでしょ？ どうせざぁこだし♡",
       "atashi no namae, oboetenai desho? douse zaa-ko da shi♡", "我的名字，你多半没记住吧？反正是杂鱼嘛♡", "假装赌气"),
    _l("ja-zako-20", "ja", "zako", 5, "おにーさんの戦い方、教科書に載せたら「反面教師」で載るよ♡ ざぁこ♡",
       "onii-san no tatakaikata, kyoukasho ni nosetara hanmen kyoushi de noru yo♡ zaa-ko♡", "哥哥的打法，要是上教科书会作为反面教材上哦♡ 杂鱼♡", "一本正经"),
    _l("ja-zako-21", "ja", "zako", 5, "ざぁこ♡ ざぁこ♡ って言いすぎて、あたしの喉が心配になるレベル♡",
       "zaa-ko♡ zaa-ko♡ tte iisugite, atashi no nodo ga shinpai ni naru reberu♡", "叫你杂鱼♡ 杂鱼♡ 叫太多，都到该担心我嗓子的程度了♡", "喘口气"),
    _l("ja-clumsy-14", "ja", "clumsy", 3, "え、それ取ろうとして落とすの？ 手がおもちゃかな？♡",
       "e, sore torou to shite otosu no? te ga omocha kana?♡", "诶，想拿那个结果掉了？你的手是玩具吗？♡", "不可思议"),
    _l("ja-clumsy-15", "ja", "clumsy", 4, "おにーさんの手、滑り止めつきの人生が必要だね♡ ざぁこ♡",
       "onii-san no te, suberidome tsuki no jinsei ga hitsuyou da ne♡ zaa-ko♡", "哥哥的手，需要带防滑的人生呢♡ 杂鱼♡", "认真建议"),
    _l("ja-clumsy-16", "ja", "clumsy", 4, "一回も成功しないの、逆にすごいよ♡ ざぁこ♡",
       "ikkai mo seikou shinai no, gyaku ni sugoi yo♡ zaa-ko♡", "一次都没成功，反而很厉害哦♡ 杂鱼♡", "半夸半损"),
    _l("ja-clumsy-17", "ja", "clumsy", 5, "その器用さでよく生きてるね♡ あたしが守ってあげよっか、ざぁこ♡",
       "sono kiyousa de yoku ikiteru ne♡ atashi ga mamotte ageyokka, zaa-ko♡", "靠这点手巧还能活着，真不容易♡ 要不要我保护你，杂鱼♡", "怜爱地嘲笑"),
    _l("ja-clumsy-18", "ja", "clumsy", 5, "失敗の回数だけは、あたしの負けだよ♡ ざぁこ♡",
       "shippai no kaisuu dake wa, atashi no make da yo♡ zaa-ko♡", "单论失败次数，是我输了哦♡ 杂鱼♡", "甘拜下风"),
    _l("ja-slow-12", "ja", "slow", 1, "のんびりでいいよ〜♡ 待つの慣れてるし♡",
       "nonbiri de ii yo~♡ matsu no nareteru shi♡", "慢悠悠也没关系哦～♡ 我习惯等了♡", "宽容"),
    _l("ja-slow-13", "ja", "slow", 3, "まだ準備中？ あたし、先に遊んでるね♡",
       "mada junbi chuu? atashi, saki ni asonderu ne♡", "还在准备？我先玩着哦♡", "叹气"),
    _l("ja-slow-14", "ja", "slow", 3, "おにーさんの手、あたしの半分の速さだよ？♡ ざぁこ♡",
       "onii-san no te, atashi no hanbun no hayasa da yo?♡ zaa-ko♡", "哥哥的手，只有我一半的速度哦？♡ 杂鱼♡", "比划"),
    _l("ja-slow-15", "ja", "slow", 4, "待ちくたびれて、あたしの尻尾の毛が抜けちゃったよ♡ ざぁこ♡",
       "machikuta bite, atashi no shippo no ke ga nukechatta yo♡ zaa-ko♡", "等得我尾巴毛都掉了♡ 杂鱼♡", "夸张抱怨"),
    _l("ja-slow-16", "ja", "slow", 4, "一分待つのに、あたしは三回あくびしたよ？♡",
       "ippun matsu no ni, atashi wa sankai akubi shita yo?♡", "就等一分钟，我都打了三个哈欠哦？♡", "睡眼惺忪"),
    _l("ja-slow-17", "ja", "slow", 5, "おにーさんの速度って、カタツムリと競走したら負けるやつだよね♡ ざぁこ♡",
       "onii-san no sokudo tte, katatsumuri to kyousou shitara makeru yatsu da yo ne♡ zaa-ko♡", "哥哥的速度，跟蜗牛赛跑会输那种吧♡ 杂鱼♡", "认真分析"),
    _l("ja-slow-18", "ja", "slow", 5, "あたしが先に寝て、起きて、まだ待ってるんだけど♡ ざぁこ♡",
       "atashi ga saki ni nete, okite, mada matteru n da kedo♡ zaa-ko♡", "我先睡了、醒了，结果还在等哦♡ 杂鱼♡", "无语"),
    _l("ja-lose-12", "ja", "lose", 3, "あれ、画面が灰色？ またおにーさんの負け？♡",
       "are, gamen ga haiiro? mata onii-san no make?♡", "咦，画面变灰了？又是哥哥输了？♡", "探头看"),
    _l("ja-lose-13", "ja", "lose", 3, "負けたって顔してる♡ わかりやすすぎ♡",
       "maketa tte kao shiteru♡ wakariyasusugi♡", "你一脸「输了」的表情♡ 太好懂了♡", "偷笑"),
    _l("ja-lose-14", "ja", "lose", 4, "おにーさんの負け試合、あたしの方が覚えてるよ？♡ ざぁこ♡",
       "onii-san no make jiai, atashi no hou ga oboeteru yo?♡ zaa-ko♡", "哥哥输过的比赛，我记得比你还清楚哦？♡ 杂鱼♡", "记仇"),
    _l("ja-lose-15", "ja", "lose", 4, "その負け方、あとで見返すと恥ずかしいよ？♡ ざぁこ♡",
       "sono makekata, ato de mikaesu to hazukashii yo?♡ zaa-ko♡", "那种输法，以后回看会害羞的哦？♡ 杂鱼♡", "坏笑"),
    _l("ja-lose-16", "ja", "lose", 5, "連敗してるのに表情が明るいの、ある意味才能♡ ざぁこ♡",
       "renpai shiteru no ni hyoujou ga akarui no, aru imi sainou♡ zaa-ko♡", "连败着表情却很开朗，某种意义上算才能♡ 杂鱼♡", "佩服"),
    _l("ja-lose-17", "ja", "lose", 5, "おにーさんの負け記録、あたしの日記より長いよ♡ ざぁこ♡",
       "onii-san no make kiroku, atashi no nikki yori nagai yo♡ zaa-ko♡", "哥哥的败绩，比我的日记还长哦♡ 杂鱼♡", "翻页"),
    _l("ja-idle-13", "ja", "idle", 3, "まだかな〜♡ あたし、窓の外ずっと見てるよ♡",
       "mada kana~♡ atashi, mado no soto zutto miteru yo♡", "还没来吗～♡ 我一直看着窗外哦♡", "望窗"),
    _l("ja-idle-14", "ja", "idle", 3, "来ないなら、あたしから行ってあげよっか？♡",
       "konai nara, atashi kara itte ageyokka?♡", "不来？那我去找你好了？♡", "起身"),
    _l("ja-idle-15", "ja", "idle", 4, "待ってる間に、おにーさんの分の茶も冷めちゃったよ♡ ざぁこ♡",
       "matteru aida ni, onii-san no bun no cha mo sametchatta yo♡ zaa-ko♡", "等你的时候，连你那份茶都凉了哦♡ 杂鱼♡", "看茶杯"),
    _l("ja-idle-16", "ja", "idle", 4, "タイマー見るの、もう十回目だよ？♡ ざぁこ♡",
       "taimaa miru no, mou juukkai me da yo?♡ zaa-ko♡", "看计时器，已经第十次了哦？♡ 杂鱼♡", "叹气"),
    _l("ja-idle-17", "ja", "idle", 5, "約束の時間、あたしの記憶から消えそうだよ♡ ざぁこ♡",
       "yakusoku no jikan, atashi no kioku kara kiesou da yo♡ zaa-ko♡", "约定的时间，快要从我记忆里消失了哦♡ 杂鱼♡", "冷漠"),
    _l("ja-idle-18", "ja", "idle", 5, "待ちぼうけの名人に、おにーさんを推薦しておくね♡ ざぁこ♡",
       "machibouke no meijin ni, onii-san o suisen shite oku ne♡ zaa-ko♡", "我会推荐哥哥去当「傻等名人」的哦♡ 杂鱼♡", "笑眯眯"),
    _l("ja-clingy-11", "ja", "clingy", 3, "ねえ、ちょっとだけこっち見てよ♡ ざぁこ♡",
       "nee, chotto dake kocchi mite yo♡ zaa-ko♡", "呐，稍微看这边一下嘛♡ 杂鱼♡", "凑近"),
    _l("ja-clingy-12", "ja", "clingy", 3, "あたしのこと、忘れてないよね？♡ ざぁこ♡",
       "atashi no koto, wasuretenai yo ne?♡ zaa-ko♡", "没把我忘掉吧？♡ 杂鱼♡", "试探"),
    _l("ja-clingy-13", "ja", "clingy", 3, "忙しいのはわかるけど、あたしは構ってほしいの♡",
       "isogashii no wa wakaru kedo, atashi wa kamatte hoshii no♡", "我知道你忙，可我想要你理我♡", "小小声"),
    _l("ja-clingy-14", "ja", "clingy", 4, "呼んでも来ないなら、ずっと隣で待ってるからね♡ ざぁこ♡",
       "yondemo konai nara, zutto tonari de matteru kara ne♡ zaa-ko♡", "叫了也不来的话，我就在旁边一直等哦♡ 杂鱼♡", "固执"),
    _l("ja-clingy-15", "ja", "clingy", 4, "おにーさんの時間、あたしに少し分けてよ♡ ざぁこ♡",
       "onii-san no jikan, atashi ni sukoshi wakete yo♡ zaa-ko♡", "哥哥的时间，分我一点嘛♡ 杂鱼♡", "拉袖子"),
    _l("ja-clingy-16", "ja", "clingy", 5, "あたし以外のこと考えてる顔、ちょっと嫌い♡ ざぁこ♡",
       "atashi igai no koto kangaeteru kao, chotto kirai♡ zaa-ko♡", "你想着别的事情的表情，我有点讨厌♡ 杂鱼♡", "嘟嘴"),
    _l("ja-clingy-17", "ja", "clingy", 5, "無視できないくらい、うるさくしてあげようか？♡ ざぁこ♡",
       "mushi dekinai kurai, urusaku shite ageyou ka?♡ zaa-ko♡", "要不要我吵到你没法无视？♡ 杂鱼♡", "坏心眼"),
    _l("ja-praise-12", "ja", "praise", 3, "やるじゃん♡ ちょっと見直した、ざぁこ♡",
       "yaru jan♡ chotto miminaoshita, zaa-ko♡", "不错嘛♡ 稍微对你改观了，杂鱼♡", "点头"),
    _l("ja-praise-13", "ja", "praise", 3, "できたの？ えらいね♡ ざぁこにしては♡",
       "dekita no? erai ne♡ zaa-ko ni shite wa♡", "做到了？真乖♡ 作为杂鱼来说♡", "拍拍头"),
    _l("ja-praise-14", "ja", "praise", 3, "頑張ったね♡ でも次はあたしが勝つけど♡ ざぁこ♡",
       "ganbatta ne♡ demo tsugi wa atashi ga katsu kedo♡ zaa-ko♡", "很努力呢♡ 不过下次是我赢哦♡ 杂鱼♡", "宣战"),
    _l("ja-praise-15", "ja", "praise", 4, "おにーさん、今日は褒めることあるよ♡ ざぁこ♡",
       "onii-san, kyou wa homeru koto aru yo♡ zaa-ko♡", "哥哥，今天有值得夸的地方哦♡ 杂鱼♡", "假装郑重"),
    _l("ja-praise-16", "ja", "praise", 4, "すごいすごい♡ その一勝、あたしが寝てたからでしょ？♡",
       "sugoi sugoi♡ sono isshou, atashi ga neteta kara desho?♡", "好厉害好厉害♡ 那一胜，是因为我睡着了吧？♡", "敷衍鼓掌"),
    _l("ja-praise-17", "ja", "praise", 5, "歴史に残る勝利だね♡ ざぁこにしては♡",
       "rekishi ni nokoru shouri da ne♡ zaa-ko ni shite wa♡", "能载入史册的胜利呢♡ 对杂鱼来说♡", "鼓掌"),
    _l("ja-praise-18", "ja", "praise", 5, "おにーさんが本気出せば、あたしも少しは焦るかも♡ …少しだけね、ざぁこ♡",
       "onii-san ga honki daseba, atashi mo sukoshi wa aseru kamo♡ ...sukoshi dake ne, zaa-ko♡", "哥哥要真认真起来，我可能也会急一下♡ ……就一下哦，杂鱼♡", "别过脸"),
)

# ---------------------------------------------------------------------------
# Normalisation / parsing helpers
# ---------------------------------------------------------------------------

_LANGUAGE_ALIASES = {
    "ja": "ja", "jp": "ja", "jpn": "ja", "japanese": "ja", "日语": "ja", "日語": "ja", "日本語": "ja",
    "zh": "zh", "cn": "zh", "zh-cn": "zh", "zh_cn": "zh", "chinese": "zh", "中文": "zh",
    "简体": "zh", "简体中文": "zh", "simplified chinese": "zh",
    "tw": "tw", "zh-tw": "tw", "zh_tw": "tw", "zh-hant": "tw", "zh_hant": "tw",
    "traditional chinese": "tw", "繁体": "tw", "繁体中文": "tw", "繁體": "tw", "繁體中文": "tw",
    "台灣": "tw", "台湾": "tw", "taiwan": "tw", "hant": "tw",
    "en": "en", "en-us": "en", "en_us": "en", "english": "en", "英语": "en", "英文": "en",
    "ko": "ko", "kr": "ko", "ko-kr": "ko", "korean": "ko", "韩语": "ko", "韓語": "ko", "한국어": "ko",
    "es": "es", "spa": "es", "spanish": "es", "espanol": "es", "español": "es",
    "西班牙语": "es", "西语": "es",
    "fr": "fr", "fra": "fr", "french": "fr", "francais": "fr", "français": "fr",
    "法语": "fr", "法語": "fr",
    "de": "de", "deu": "de", "german": "de", "deutsch": "de", "德语": "de", "德語": "de",
    "ru": "ru", "rus": "ru", "russian": "ru", "русский": "ru", "俄语": "ru", "俄語": "ru",
    "th": "th", "tha": "th", "thai": "th", "ไทย": "th", "泰语": "th", "泰語": "th",
    "vi": "vi", "vie": "vi", "vietnamese": "vi", "tieng viet": "vi", "tiếng việt": "vi",
    "越南语": "vi", "越南語": "vi",
    "id": "id", "ind": "id", "indonesian": "id", "bahasa": "id", "bahasa indonesia": "id",
    "印尼语": "id", "印尼語": "id", "印度尼西亚语": "id",
    "mix": "mix", "mixed": "mix", "all": "mix", "混合": "mix",
}
_CATEGORY_ALIASES = {
    "zako": "zako", "杂鱼": "zako", "雑魚": "zako", "자코": "zako", "weak": "zako",
    "clumsy": "clumsy", "手笨": "clumsy", "失误": "clumsy", "ドジ": "clumsy", "덤벙": "clumsy",
    "slow": "slow", "慢": "slow", "磨蹭": "slow", "のろま": "slow", "느림": "slow",
    "lose": "lose", "输": "lose", "失败": "lose", "負け": "lose", "패배": "lose",
    "idle": "idle", "waiting": "idle", "还没到": "idle", "等待": "idle", "待機": "idle", "대기": "idle",
    "clingy": "clingy", "黏人": "clingy", "撒娇": "clingy", "構って": "clingy", "애정": "clingy",
    "praise": "praise", "夸奖": "praise", "傲娇": "praise", "ツンデレ": "praise", "칭찬": "praise",
}


def normalize_language(value: Any, default: str = "ja") -> str:
    """Map user/model input to a language code, ``mix``, or the default."""

    raw = str(value or "").strip().lower()
    if raw in {"", "auto", "default", "自动"}:
        return normalize_language(default, "ja") if default not in {"", "auto"} else "ja"
    return _LANGUAGE_ALIASES.get(raw, _LANGUAGE_ALIASES.get(default, "ja"))


def normalize_category(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"", "auto", "any", "random", "自动"}:
        return "auto"
    return _CATEGORY_ALIASES.get(raw, "auto")


def clamp_intensity(value: Any, default: int = 2) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = int(default)
    return max(1, min(5, number))


def clamp_strength(value: Any, default: int = 100) -> int:
    """Output strength of the taunt, 0-100 (like a thinking-effort dial)."""

    try:
        number = int(value)
    except (TypeError, ValueError):
        number = int(default)
    return max(0, min(100, number))


def clamp_count(value: Any, default: int = 1) -> int:
    """How many taunt lines one delivery contains (1-30)."""

    try:
        number = int(value)
    except (TypeError, ValueError):
        number = int(default)
    return max(1, min(1000, number))


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on", "是", "開"}:
            return True
        if text in {"0", "false", "no", "off", "否", "關"}:
            return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    return default


def language_options() -> tuple[dict[str, str], ...]:
    """Selectable languages for the control panel: the 12 codes plus ``mix``.

    The panel renders these labels; keeping them here means the panel, the
    selector and the tests all read the same list.
    """

    options: list[dict[str, str]] = [
        {
            "code": code,
            "name": LANGUAGE_NAMES.get(code, code),
            "native": LANGUAGE_NATIVE_NAMES.get(code, code),
        }
        for code in LANGUAGES
    ]
    options.append({"code": "mix", "name": "混合语言", "native": "Mix"})
    return tuple(options)


def normalize_delivery(value: Any, default: str = "join") -> str:
    """Map config input to ``join`` or ``separate``."""

    raw = str(value or "").strip().lower()
    aliases = {
        "join": "join", "merged": "join", "merge": "join", "read": "join",
        "融入": "join", "跟随": "join", "一起": "join",
        "separate": "separate", "respond": "separate", "own": "separate",
        "separate_turn": "separate", "单独": "separate", "另起": "separate",
    }
    fallback = default if default in PROACTIVE_DELIVERIES else "join"
    return aliases.get(raw, fallback)


def normalize_config(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, Mapping) else {}
    return {
        "default_language": normalize_language(data.get("default_language", "ja"), "ja"),
        "default_intensity": clamp_intensity(data.get("default_intensity", 2)),
        "multi_line": _as_bool(data.get("multi_line", False), False),
        "double_output": _as_bool(data.get("double_output", False), False),
        "taunt_count": clamp_count(data.get("taunt_count", 1)),
        "auto_taunt": _as_bool(data.get("auto_taunt", False), False),
        "auto_taunt_interval_minutes": max(
            0, min(180, _safe_int(data.get("auto_taunt_interval_minutes", 0), 0))
        ),
        "auto_taunt_max_per_session": max(
            1, min(50, _safe_int(data.get("auto_taunt_max_per_session", 8), 8))
        ),
        "auto_taunt_category": normalize_category(data.get("auto_taunt_category", "auto")),
        "output_strength": clamp_strength(data.get("output_strength", 100)),
        "quiet_hours": str(data.get("quiet_hours", "23:00-08:00") or "")[:32],
        "include_romaji": _as_bool(data.get("include_romaji", True), True),
        "include_translation": _as_bool(data.get("include_translation", True), True),
        "follow_host_proactive": _as_bool(data.get("follow_host_proactive", True), True),
        "proactive_delivery": normalize_delivery(data.get("proactive_delivery", "join"), "join"),
    }


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Situation -> category heuristics
# ---------------------------------------------------------------------------

_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("lose", (
        "输了", "输掉", "输", "失败", "死了", "挂了", "团灭", "败北", "没打过",
        "lose", "lost", "defeat", "game over", "died",
        "負け", "負けた", "死んだ", "全滅",
        "졌", "패배", "죽었",
        "perdi", "perdí", "derrota", "perdu", "verloren", "проиграл", "проиграла",
        "แพ้", "thua", "kalah",
    )),
    ("clumsy", (
        "失误", "手滑", "笨", "手残", "点错", "按错", "踩空", "摔", "坑",
        "mistake", "miss", "clumsy", "misclick", "wrong button",
        "ミス", "へた", "ドジ", "滑った",
        "실수", "덤벙", "못해",
        "torpe", "maladroit", "daneben", "опечатк", "опять мимо",
        "พลาด", "hụt", "meleset",
    )),
    ("idle", (
        "还没到", "没来", "不在", "等你", "等待", "好久没", "没动静", "人呢",
        "not here", "not yet", "waiting for you", "idle", "absent",
        "まだ来ない", "到着", "いない", "待機",
        "아직", "안 왔", "기다",
        "todavía no", "todavia no", "pas encore", "noch nicht", "ещё не",
        "ยังไม่มา", "chưa đến", "belum datang",
    )),
    ("slow", (
        "慢", "磨蹭", "拖延", "等太", "等好久", "反应慢", "卡",
        "slow", "waiting", "took forever", "lag",
        "遅い", "のろ", "待たせ", "まだ",
        "느려", "기다",
        "lento", "trop lent", "lentement", "langsam", "медлен",
        "ช้า", "chậm", "lambat",
    )),
    ("clingy", (
        "理我", "看我", "陪我", "寂寞", "无聊", "别走", "关注",
        "look at me", "pay attention", "lonely", "ignore",
        "構って", "見て", "寂しい", "無視",
        "보고", "관심", "외로",
        "mírame", "mirame", "occupe-toi", "kümmer", "внимание",
        "สนใจ", "để ý", "perhatikan",
    )),
    ("praise", (
        "赢了", "成功", "过了", "厉害", "好棒", "第一", "满分", "做到了",
        "win", "won", "success", "great", "cleared", "perfect",
        "勝った", "成功", "すごい", "クリア",
        "이겼", "성공", "잘했",
        "gané", "gane", "gagné", "gewonnen", "выиграл",
        "ชนะ", "thắng", "menang",
    )),
    ("zako", (
        "杂鱼", "雑魚", "弱", "菜", "不行", "就这", "zako", "weak", "noob",
        "ざこ", "ざぁこ", "弱い", "へた",
        "자코", "약해", "못해",
        "débil", "debil", "schwach", "слаб", "อ่อน", "yếu", "lemah",
    )),
)


def infer_category(situation: Any) -> str:
    """Best-effort category from a free-form situation string."""

    text = str(situation or "").strip().lower()
    if not text:
        return "auto"
    for category, keywords in _CATEGORY_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return category
    return "auto"


# ---------------------------------------------------------------------------
# Quiet hours
# ---------------------------------------------------------------------------

_QUIET_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def in_quiet_hours(now: datetime, spec: str) -> bool:
    """Return True when ``now`` falls in ``HH:MM-HH:MM`` (overnight supported)."""

    match = _QUIET_RE.match(str(spec or ""))
    if not match:
        return False
    start_h, start_m, end_h, end_m = (int(part) for part in match.groups())
    if not (0 <= start_h <= 23 and 0 <= end_h <= 23):
        return False
    if not (0 <= start_m <= 59 and 0 <= end_m <= 59):
        return False
    current = now.hour * 60 + now.minute
    start = start_h * 60 + start_m
    end = end_h * 60 + end_m
    if start == end:
        return False
    if start < end:
        return start <= current < end
    return current >= start or current < end


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------

_MIX_WEIGHTS: dict[str, float] = {
    "ja": 0.35,
    "zh": 0.12,
    "tw": 0.04,
    "en": 0.12,
    "ko": 0.09,
    "es": 0.07,
    "fr": 0.06,
    "de": 0.05,
    "ru": 0.04,
    "th": 0.02,
    "vi": 0.02,
    "id": 0.02,
}

_CATEGORY_WEIGHTS: dict[str, float] = {
    "zako": 0.26,
    "idle": 0.18,
    "clumsy": 0.14,
    "slow": 0.12,
    "lose": 0.12,
    "clingy": 0.09,
    "praise": 0.09,
}


class TauntSelector:
    """Choose a line, avoiding immediate repeats.

    The selector is process-local and keeps only line ids in a bounded deque.
    It is safe to call from an asyncio entry and from the timer thread.
    """

    def __init__(self, *, rng: random.Random | None = None, recent_limit: int = 12) -> None:
        self._rng = rng or random.Random()
        self._recent: deque[str] = deque(maxlen=max(1, int(recent_limit)))
        self._lock = threading.Lock()
        self.default_language = "ja"

    def set_default_language(self, language: str) -> None:
        # The default is consulted by callers before select(); kept as a
        # convenience for the facade.
        self.default_language = normalize_language(language, "ja")

    @property
    def recent_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._recent)

    def select(
        self,
        *,
        language: str = "auto",
        category: str = "auto",
        intensity: int | None = None,
        situation: str = "",
        default_language: str = "ja",
    ) -> TauntLine:
        resolved_category = normalize_category(category)
        if resolved_category == "auto":
            resolved_category = infer_category(situation)
        if resolved_category == "auto":
            categories = tuple(_CATEGORY_WEIGHTS)
            weights = tuple(_CATEGORY_WEIGHTS[item] for item in categories)
            resolved_category = self._rng.choices(categories, weights=weights, k=1)[0]
        level = clamp_intensity(intensity, 2 if intensity is None else 2)
        requested = normalize_language(language, default_language)
        lang = self._pick_language(requested)
        # Never leave the requested language while it still has any line: a
        # Korean pick must not silently come back in Japanese.
        pool = self._pool(lang, resolved_category, level)
        if not pool:
            pool = self._pool_any_intensity(lang, resolved_category)
        if not pool:
            pool = self._pool_any_category(lang, level)
        if not pool:
            pool = [line for line in LINES if line.lang == lang]
        if not pool:
            pool = self._pool_by_category(resolved_category, level)
        if not pool:
            pool = [line for line in LINES if line.intensity <= level]
        if not pool:
            pool = list(LINES)

        chosen = self._choose(pool)
        with self._lock:
            self._recent.append(chosen.id)
        return chosen

    def select_mixed(
        self,
        *,
        category: str = "auto",
        intensity: int | None = None,
        situation: str = "",
        count: int = 2,
        default_language: str = "ja",
    ) -> list[TauntLine]:
        """Pick ``count`` lines from different languages for the mix mode.

        Languages are drawn *uniformly* and shuffled, so the mix is not
        Japanese-first: the first line is any of the twelve languages with the
        same probability, and each delivery uses a different country's line.
        """

        wanted = max(1, min(1000, int(count)))
        languages = list(LANGUAGES)
        self._rng.shuffle(languages)
        chosen: list[TauntLine] = []
        seen: set[str] = set()
        for code in languages:
            if len(chosen) >= wanted:
                break
            candidate = self.select(
                language=code,
                category=category,
                intensity=intensity,
                situation=situation,
                default_language=default_language,
            )
            if candidate.lang != code or candidate.id in seen:
                continue
            seen.add(candidate.id)
            chosen.append(candidate)

        # More lines than there are languages: keep going in mixed mode.
        for _ in range(wanted * 3):
            if len(chosen) >= wanted:
                break
            candidate = self.select(
                language="mix",
                category=category,
                intensity=intensity,
                situation=situation,
                default_language=default_language,
            )
            if candidate.id in seen:
                continue
            seen.add(candidate.id)
            chosen.append(candidate)

        # Unlimited request: once every unique line is used, cycle the bank.
        while len(chosen) < wanted:
            chosen.append(self._rng.choice(LINES))
        return chosen

    def select_bundle(
        self,
        *,
        language: str = "auto",
        category: str = "auto",
        intensity: int | None = None,
        situation: str = "",
        count: int = 1,
        default_language: str = "ja",
    ) -> list[TauntLine]:
        """Return ``count`` lines for one delivery.

        ``mix`` returns one line per language (all different); a concrete
        language returns several lines of that same language, never mixing in
        another country.
        """

        wanted = max(1, min(1000, int(count)))
        requested = normalize_language(language, default_language)
        if requested == "mix":
            # "Mixed" only makes sense with at least two countries.
            return self.select_mixed(
                category=category,
                intensity=intensity,
                situation=situation,
                count=max(2, wanted),
                default_language=default_language,
            )
        picked: list[TauntLine] = []
        seen: set[str] = set()
        for _ in range(wanted * 4):
            if len(picked) >= wanted:
                break
            line = self.select(
                language=requested,
                category=category,
                intensity=intensity,
                situation=situation,
                default_language=default_language,
            )
            if line.id in seen:
                continue
            seen.add(line.id)
            picked.append(line)

        # A narrow mood/intensity pool may not hold ``count`` distinct lines;
        # widen inside the same language before giving up on the count.
        if len(picked) < wanted:
            level = clamp_intensity(intensity, 2)
            cat = normalize_category(category)
            tiers = (
                [line for line in LINES if line.lang == requested and line.category == cat],
                [line for line in LINES if line.lang == requested and line.intensity <= level],
                [line for line in LINES if line.lang == requested],
            )
            for tier in tiers:
                if len(picked) >= wanted:
                    break
                self._rng.shuffle(tier)
                for line in tier:
                    if len(picked) >= wanted:
                        break
                    if line.id in seen:
                        continue
                    seen.add(line.id)
                    picked.append(line)

        if not picked:
            picked.append(
                self.select(
                    language=requested,
                    category=category,
                    intensity=intensity,
                    situation=situation,
                    default_language=default_language,
                )
            )
        # Unlimited request: the language bank is finite, so wrap around.
        pool = [line for line in LINES if line.lang == requested] or list(LINES)
        while len(picked) < wanted:
            picked.append(self._rng.choice(pool))
        return picked

    def select_many(self, count: int, **kwargs: Any) -> list[TauntLine]:
        wanted = max(0, min(20, int(count)))
        return [self.select(**kwargs) for _ in range(wanted)]

    def _pick_language(self, requested: str) -> str:
        if requested == "mix":
            languages = tuple(_MIX_WEIGHTS)
            weights = tuple(_MIX_WEIGHTS[item] for item in languages)
            return self._rng.choices(languages, weights=weights, k=1)[0]
        return requested if requested in LANGUAGES else "ja"

    @staticmethod
    def _pool(lang: str, category: str, max_intensity: int) -> list[TauntLine]:
        return [
            line for line in LINES
            if line.lang == lang and line.category == category and line.intensity <= max_intensity
        ]

    @staticmethod
    def _pool_any_intensity(lang: str, category: str) -> list[TauntLine]:
        return [line for line in LINES if line.lang == lang and line.category == category]

    @staticmethod
    def _pool_any_category(lang: str, max_intensity: int) -> list[TauntLine]:
        return [
            line for line in LINES
            if line.lang == lang and line.intensity <= max_intensity
        ]

    @staticmethod
    def _pool_by_category(category: str, max_intensity: int) -> list[TauntLine]:
        pool = [
            line for line in LINES
            if line.category == category and line.intensity <= max_intensity
        ]
        # Japanese is the primary language, so prefer it when falling back.
        return sorted(pool, key=lambda line: (line.lang != "ja", line.intensity, line.id))

    def _choose(self, pool: Sequence[TauntLine]) -> TauntLine:
        with self._lock:
            recent = set(self._recent)
        fresh = [line for line in pool if line.id not in recent]
        return self._rng.choice(fresh or list(pool))


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------


def effective_auto_interval_seconds(
    configured_minutes: Any,
    *,
    host_interval_seconds: int = 0,
    follow_host: bool = True,
) -> int:
    """Resolve the auto-taunt cadence.

    * configured 5-180 -> that many minutes.
    * configured 0 + follow_host -> the host's proactive interval, at least
      5 minutes (and at most 60 minutes).
    * anything else -> a conservative 20-minute fallback.
    """

    minutes = max(0, min(180, _safe_int(configured_minutes, 0)))
    if minutes > 0:
        return max(5, minutes) * 60
    if follow_host and host_interval_seconds > 0:
        return max(300, min(3600, int(host_interval_seconds)))
    return 20 * 60


def library_summary(
    *,
    language: str | None = None,
    category: str | None = None,
    limit: int = 4,
) -> dict[str, Any]:
    """Counts and samples for the ``taunt_library`` entry."""

    lang = normalize_language(language, "ja") if language else None
    if lang == "mix":
        lang = None
    cat = normalize_category(category) if category else None
    if cat == "auto":
        cat = None

    selected = [
        line for line in LINES
        if (lang is None or line.lang == lang) and (cat is None or line.category == cat)
    ]
    counts_by_language = {code: 0 for code in LANGUAGES}
    counts_by_category = {code: 0 for code in CATEGORIES}
    for line in LINES:
        counts_by_language[line.lang] = counts_by_language.get(line.lang, 0) + 1
        counts_by_category[line.category] = counts_by_category.get(line.category, 0) + 1

    sample_count = max(1, min(12, int(limit)))
    samples: list[dict[str, Any]] = []
    if selected:
        step = max(1, len(selected) // sample_count)
        for index in range(0, min(len(selected), sample_count * step), step):
            samples.append(selected[index].as_payload())
            if len(samples) >= sample_count:
                break

    return {
        "total": len(LINES),
        "filtered": len(selected),
        "by_language": counts_by_language,
        "by_category": counts_by_category,
        "language": lang or "all",
        "category": cat or "all",
        "samples": samples,
    }


def sample_lines(
    intensity: Any,
    *,
    language: str = "ja",
    category: str = "auto",
    limit: int = 4,
) -> list[TauntLine]:
    """Return representative lines for one level, without touching the selector.

    The control panel previews what a level sounds like.  It must stay pure:
    opening the panel is not a taunt, so it must not consume the no-repeat
    history of :class:`TauntSelector` (otherwise the panel would silently
    starve the dialogue selector).  Selection is deterministic: same level in,
    same lines out.
    """

    level = clamp_intensity(intensity, 2)
    lang = normalize_language(language, "ja")
    cat = normalize_category(category)
    wanted = max(1, min(12, int(limit)))

    exact: list[TauntLine] = []
    lower: list[TauntLine] = []
    for line in LINES:
        if line.lang != lang:
            continue
        if cat != "auto" and line.category != cat:
            continue
        if line.intensity == level:
            exact.append(line)
        elif line.intensity < level:
            lower.append(line)

    # Exact-level lines first (highest intensity wins for a level-3 preview),
    # then quieter lines so level 3 still shows something on a thin bank.
    lower.sort(key=lambda line: line.intensity, reverse=True)
    return (exact + lower)[:wanted]


def sample_mixed(
    intensity: Any,
    *,
    count: int = 2,
) -> list[TauntLine]:
    """Deterministic multi-language preview for the control panel.

    Rotates the starting language with the level so the panel shows a real
    mixed sample instead of always Japanese, while staying stable enough to
    render the same preview on every refresh.
    """

    level = clamp_intensity(intensity, 2)
    wanted = max(2, min(3, int(count)))
    ordered = list(LANGUAGES)
    start = level % len(ordered)
    rotated = ordered[start:] + ordered[:start]
    picked: list[TauntLine] = []
    for code in rotated:
        if len(picked) >= wanted:
            break
        candidates = sample_lines(level, language=code, limit=1)
        if candidates:
            picked.append(candidates[0])
    return picked


def strength_clause(strength: Any) -> str:
    """Describe the output strength (0-100) to the dialogue model."""

    value = clamp_strength(strength, 100)
    if value >= 100:
        return (
            "输出强度：100%（拉满！把嘲讽的语气、尾音和欠揍程度开到最大，"
            "但依然只是玩闹，不得越界）"
        )
    if value >= 70:
        return f"输出强度：{value}%（用力一点，语气更欠揍、更得意）"
    if value >= 30:
        return f"输出强度：{value}%（正常发挥就好）"
    return f"输出强度：{value}%（克制一点，轻轻带过，像普通吐槽）"


def delivery_prompt(
    line: TauntLine,
    *,
    situation: str = "",
    include_romaji: bool = True,
    include_translation: bool = True,
    auto: bool = False,
    extra: Sequence[TauntLine] = (),
    strength: Any = 100,
    double: bool = False,
) -> str:
    """Build the instruction the dialogue model receives.

    A single line is delivered verbatim in its own language.  ``extra`` turns
    the delivery into a mixed-language taunt (the ``mix`` mode): several lines
    from different countries, spoken one after another.

    ``{MASTER_NAME}`` is expanded host-side (the plugin does not know which
    session receives the push).
    """

    master = "{MASTER_NAME}"
    intro = "现在是自动嘲讽时间" if auto else "现在是猫娘嘲讽时间"
    bundle = [line, *extra]

    if len(bundle) == 1:
        language_name = LANGUAGE_NAMES.get(line.lang, line.lang)
        parts = [
            f"{intro}。请用{language_name}对{master}说下面这句，"
            "保持你平时的猫娘语气，只输出这一句（最多加一个语气词或一声猫叫），"
            "不要解释、不要说教、不要道歉：",
            f"「{line.text}」",
        ]
        detail: list[str] = []
        if include_translation and line.meaning:
            detail.append(f"中文意思：{line.meaning}")
        if line.tone:
            detail.append(f"语气：{line.tone}")
        if detail:
            parts.append("（" + "；".join(detail) + "）")
        if include_romaji and line.romaji:
            parts.append(f"罗马音参考：{line.romaji}")
        parts.append(
            f"语言要求：这句是{language_name}，必须原样说出来；"
            "不要翻译成中文、日语或其他语言，也不要替换成别的句子。"
            f"第一句就直接用{language_name}开口，不要先用日语、中文或任何其他语言铺垫、解释、念开场白。"
        )
        if situation.strip():
            parts.append(f"可以自然地带一句当前情境：{situation.strip()[:120]}")
        parts.append(strength_clause(strength))
        if double:
            parts.append("输出倍数：×2（双倍输出已开启，句数和力度都翻倍）")
        parts.append("规则：" + TAUNT_RULES)
        return "\n".join(parts)

    languages = {item.lang for item in bundle}
    if len(languages) == 1:
        only = LANGUAGE_NAMES.get(bundle[0].lang, bundle[0].lang)
        parts = [
            f"{intro}。这次要连着用{only}说{len(bundle)}句嘲讽{master}，按下面的顺序：",
        ]
    else:
        parts = [
            f"{intro}。这次要用{len(languages)}种不同的语言连着嘲讽{master}，"
            "按下面的顺序，每种语言各说一句：",
        ]
    for index, item in enumerate(bundle, start=1):
        language_name = LANGUAGE_NAMES.get(item.lang, item.lang)
        parts.append(f"{index}. {language_name}：「{item.text}」")
        if include_translation and item.meaning:
            parts.append(f"   （中文意思：{item.meaning}）")
    if len(languages) == 1:
        parts.append(
            "语言要求：这几句都用同一种语言说出来，不要中途换成别的语言，也不要跳过任何一句。"
            "第一句就直接用这种语言开口，不要先用日语、中文或任何其他语言铺垫。"
        )
    else:
        parts.append(
            "语言要求：每一句都要用该语言本来的写法说出来，不要把这几种语言"
            "统一翻译成日语或中文，也不要跳过其中任何一种。"
            "第一句就按序号 1 的语言开口，不要额外加日语、中文或其他语言的开场白。"
        )
    if situation.strip():
        parts.append(f"可以自然地带一句当前情境：{situation.strip()[:120]}")
    parts.append(strength_clause(strength))
    if double:
        parts.append("输出倍数：×2（双倍输出已开启，句数和力度都翻倍）")
    parts.append("规则：" + TAUNT_RULES)
    return "\n".join(parts)


def pretty_line(line: TauntLine) -> str:
    suffix = f"（{line.meaning}）" if line.meaning else ""
    return f"{line.text}{suffix}"


def as_payload(
    line: TauntLine,
    *,
    include_romaji: bool = True,
    include_translation: bool = True,
) -> dict[str, Any]:
    return line.as_payload(
        include_romaji=include_romaji,
        include_translation=include_translation,
    )


def counts() -> dict[str, Any]:
    """Small, stable summary used by tests and the status entry."""

    by_language = {code: 0 for code in LANGUAGES}
    by_category = {code: 0 for code in CATEGORIES}
    for line in LINES:
        by_language[line.lang] += 1
        by_category[line.category] += 1
    return {
        "total": len(LINES),
        "by_language": by_language,
        "by_category": by_category,
    }


def iter_lines(
    *,
    language: str | None = None,
    category: str | None = None,
) -> Iterable[TauntLine]:
    for line in LINES:
        if language and line.lang != language:
            continue
        if category and line.category != category:
            continue
        yield line