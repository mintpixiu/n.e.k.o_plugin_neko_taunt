"""Portable tests for the SDK-free line bank and selector (Linux CI safe)."""

from __future__ import annotations

import random
from datetime import datetime
from pathlib import Path

import pytest

# Imported through pytest so the local module is not a top-level import that
# older ruff/isort versions want to regroup differently.
lines = pytest.importorskip("lines")

ROOT = Path(__file__).resolve().parents[1]


def test_bank_is_large_and_japanese_is_the_largest_language() -> None:
    counts = lines.counts()
    assert counts["total"] >= 300
    assert len(lines.LANGUAGES) == 12
    assert counts["by_language"]["ja"] >= 80
    others = [counts["by_language"][code] for code in lines.LANGUAGES if code != "ja"]
    # Japanese stays the largest single language even with twelve shipped.
    assert all(counts["by_language"]["ja"] > value for value in others)
    # Every requested language is genuinely present and usable.
    for code in lines.LANGUAGES:
        assert counts["by_language"][code] >= 12, code


def test_every_line_is_well_formed() -> None:
    seen_ids: set[str] = set()
    for line in lines.LINES:
        assert line.id not in seen_ids, f"duplicate id {line.id}"
        seen_ids.add(line.id)
        assert line.lang in lines.LANGUAGES, line.id
        assert line.category in lines.CATEGORIES, line.id
        assert 1 <= line.intensity <= 5, line.id
        assert line.text.strip(), line.id
        assert line.meaning.strip(), line.id
        assert line.tone.strip(), line.id

    for line in lines.LINES:
        if line.lang == "ja":
            assert line.romaji.strip(), f"{line.id} has no romaji"
        else:
            assert not line.romaji, f"{line.id} should not carry romaji"


def test_japanese_bank_fills_every_mood_and_level() -> None:
    """Japanese is the flagship language: no empty cell in the 7 x 5 grid."""

    grid: dict[tuple[str, int], int] = {}
    for line in lines.LINES:
        if line.lang == "ja":
            key = (line.category, line.intensity)
            grid[key] = grid.get(key, 0) + 1
    for category in lines.CATEGORIES:
        for level in range(1, 6):
            assert grid.get((category, level), 0) >= 3, (category, level)


def test_every_language_covers_every_intensity() -> None:
    for code in lines.LANGUAGES:
        levels = {line.intensity for line in lines.LINES if line.lang == code}
        assert levels == {1, 2, 3, 4, 5}, (code, sorted(levels))
        categories = {line.category for line in lines.LINES if line.lang == code}
        assert categories == set(lines.CATEGORIES), (code, sorted(categories))


def test_categories_are_all_populated_per_language_or_fallback_exists() -> None:
    for code in lines.LANGUAGES:
        assert [line for line in lines.LINES if line.lang == code], code
    for category in lines.CATEGORIES:
        assert [line for line in lines.LINES if line.category == category], category


def test_sample_lines_is_deterministic_and_leaves_the_selector_alone() -> None:
    first = [line.id for line in lines.sample_lines(2)]
    second = [line.id for line in lines.sample_lines(2)]
    assert first == second
    assert first, "level 2 must produce a preview line"
    # Opening the control panel is not a taunt: it must not spend the
    # no-repeat history that the dialogue selector relies on.
    selector = lines.TauntSelector(rng=random.Random(11))
    lines.sample_lines(1)
    lines.sample_lines(3)
    assert selector.recent_ids == ()


def test_sample_lines_handles_bad_input_and_respects_level() -> None:
    for bad in (None, "", 0, 99, "abc", -3, 2.7):
        assert isinstance(lines.sample_lines(bad), list)
    low = lines.sample_lines(1)
    assert low and low[0].intensity == 1
    high = lines.sample_lines(5, limit=2)
    assert high and high[0].intensity == 5
    assert all(line.intensity <= 5 for line in high)


def test_panel_payload_exposes_the_keys_the_tsx_reads() -> None:
    """ui/panel.tsx renders these names; renaming one silently blanks the panel."""

    picked = lines.sample_lines(2)
    assert picked
    payload = lines.as_payload(picked[0])
    for key in ("text", "translation_zh", "language_name", "category_name"):
        assert key in payload, key
    assert payload["translation_zh"].strip()
    # The panel preview follows the configured default language.
    assert lines.sample_lines(2, language="zh")[0].lang == "zh"
    assert lines.sample_lines(2, language="ko")[0].lang == "ko"


def test_selector_respects_language_category_and_intensity() -> None:
    selector = lines.TauntSelector(rng=random.Random(7))
    for _ in range(80):
        line = selector.select(language="ja", category="zako", intensity=2)
        assert line.lang == "ja"
        assert line.category == "zako"
        assert line.intensity <= 2


def test_selector_avoids_immediate_repeats() -> None:
    selected = lines.TauntSelector(rng=random.Random(11), recent_limit=20)
    picked = [selected.select(language="ja", category="zako", intensity=2).id for _ in range(10)]
    assert len(picked) == len(set(picked))


def test_selector_mix_is_mostly_japanese() -> None:
    selector = lines.TauntSelector(rng=random.Random(3))
    picked = [selector.select(language="mix", category="zako", intensity=2).lang for _ in range(2000)]
    japanese_ratio = picked.count("ja") / len(picked)
    # Japanese is still the single biggest slice, but the other languages show up.
    assert 0.30 < japanese_ratio < 0.45, japanese_ratio
    assert set(picked) == set(lines.LANGUAGES)


def test_selector_falls_back_instead_of_crashing() -> None:
    selector = lines.TauntSelector(rng=random.Random(5))
    # Korean praise at intensity 3: no exact intensity-3 line exists, but the
    # selector must still return a Korean praise line.
    line = selector.select(language="ko", category="praise", intensity=3)
    assert line.lang == "ko"
    assert line.category == "praise"
    # Unknown language maps to the default (Japanese).
    line = selector.select(language="xx", category="praise", intensity=1)
    assert line.lang == "ja"


def test_selector_accepts_any_crashing_input() -> None:
    selector = lines.TauntSelector(rng=random.Random(1))
    for language in (None, "", "AUTO", "jp", "zh-cn", "KR", "mix", 123):
        for category in (None, "", "auto", "nonsense", "zako", "雑魚"):
            line = selector.select(language=language, category=category, intensity=None)
            assert isinstance(line, lines.TauntLine)


def test_language_aliases_map_to_the_twelve_codes() -> None:
    cases = {
        "jp": "ja", "JP": "ja", "日语": "ja",
        "zh-cn": "zh", "中文": "zh",
        "zh-tw": "tw", "zh_hant": "tw", "繁體中文": "tw", "台湾": "tw",
        "english": "en", "英文": "en",
        "kr": "ko", "한국어": "ko",
        "spa": "es", "español": "es", "西班牙语": "es",
        "fra": "fr", "français": "fr", "法语": "fr",
        "deu": "de", "deutsch": "de", "德语": "de",
        "rus": "ru", "русский": "ru", "俄语": "ru",
        "tha": "th", "ไทย": "th", "泰语": "th",
        "vie": "vi", "tiếng việt": "vi", "越南语": "vi",
        "ind": "id", "bahasa indonesia": "id", "印尼语": "id",
        "mix": "mix", "混合": "mix",
    }
    for raw, expected in cases.items():
        assert lines.normalize_language(raw) == expected, raw
    assert set(lines.LANGUAGES) == {value for value in cases.values() if value != "mix"}


def test_clamp_intensity_covers_five_levels() -> None:
    assert lines.clamp_intensity(0) == 1
    assert lines.clamp_intensity(1) == 1
    assert lines.clamp_intensity(3) == 3
    assert lines.clamp_intensity(5) == 5
    assert lines.clamp_intensity(99) == 5
    assert lines.clamp_intensity("4") == 4
    assert lines.clamp_intensity(None) == 2
    assert lines.clamp_intensity("abc") == 2


def test_selector_never_leaves_the_requested_language() -> None:
    """Picking Korean must never come back as Japanese (regression)."""

    selector = lines.TauntSelector(rng=random.Random(21))
    for code in lines.LANGUAGES:
        for category in lines.CATEGORIES:
            for level in range(1, 6):
                picked = selector.select(
                    language=code,
                    category=category,
                    intensity=level,
                    default_language=code,
                )
                assert picked.lang == code, (code, category, level, picked.id)
        # `auto` follows the configured default language.
        picked = selector.select(language="auto", intensity=3, default_language=code)
        assert picked.lang == code, (code, picked.id)


def test_mix_returns_lines_from_different_languages() -> None:
    selector = lines.TauntSelector(rng=random.Random(22))
    pair = selector.select_mixed(intensity=3, count=2)
    assert len(pair) == 2, pair
    assert len({line.lang for line in pair}) == 2, [line.id for line in pair]
    trio = selector.select_mixed(intensity=3, count=3)
    assert len(trio) == 3, trio
    assert len({line.lang for line in trio}) == 3, [line.id for line in trio]


def test_mix_does_not_always_start_with_japanese() -> None:
    """The first line of a mixed delivery is uniform across the 12 languages."""

    selector = lines.TauntSelector(rng=random.Random(23))
    first_langs = [selector.select_mixed(intensity=3, count=2)[0].lang for _ in range(240)]
    counts: dict[str, int] = {}
    for code in first_langs:
        counts[code] = counts.get(code, 0) + 1
    assert len(counts) >= 9, counts
    # Japanese used to be weighted at 0.35; uniform should be far below that.
    assert counts.get("ja", 0) < len(first_langs) * 0.30, counts


def test_sample_mixed_is_deterministic_and_multi_language() -> None:
    first = [(line.lang, line.id) for line in lines.sample_mixed(3)]
    second = [(line.lang, line.id) for line in lines.sample_mixed(3)]
    assert first == second
    assert len({line.lang for line in lines.sample_mixed(3)}) == 2
    # Different levels rotate the preview language instead of always Japanese.
    assert lines.sample_mixed(1)[0].lang != lines.sample_mixed(2)[0].lang


def test_delivery_prompt_hard_enforces_the_language() -> None:
    line = next(item for item in lines.LINES if item.id == "ko-zako-01")
    prompt = lines.delivery_prompt(line)
    assert "语言要求" in prompt
    assert "韩语" in prompt
    assert line.text in prompt
    assert "不要翻译" in prompt
    # No Japanese/Chinese preamble allowed before the chosen language.
    assert "不要先用日语" in prompt
    assert "第一句就直接用韩语" in prompt


def test_mixed_delivery_prompt_lists_every_language() -> None:
    japanese = next(item for item in lines.LINES if item.lang == "ja")
    korean = next(item for item in lines.LINES if item.lang == "ko")
    prompt = lines.delivery_prompt(japanese, extra=(korean,))
    assert "2种不同的语言" in prompt
    assert japanese.text in prompt and korean.text in prompt
    assert "日语" in prompt and "韩语" in prompt
    assert "不要把这几种语言" in prompt


def test_bundle_count_is_configurable_and_keeps_the_language() -> None:
    assert lines.clamp_count(0) == 1
    assert lines.clamp_count(3) == 3
    assert lines.clamp_count(99) == 99
    assert lines.clamp_count(100000) == 1000
    assert lines.clamp_count("2") == 2
    assert lines.clamp_count(None) == 1

    selector = lines.TauntSelector(rng=random.Random(31))
    for count in (1, 2, 3, 5, 12):
        bundle = selector.select_bundle(language="ko", count=count, intensity=3)
        assert len(bundle) == count, (count, len(bundle))
        assert all(line.lang == "ko" for line in bundle)
        assert len({line.id for line in bundle}) == len(bundle), "duplicate lines"

    # Unlimited request: use every Korean line, then wrap around.
    wrapped = selector.select_bundle(language="ko", count=60, intensity=3)
    assert len(wrapped) == 60, len(wrapped)
    assert all(line.lang == "ko" for line in wrapped)

    mixed = selector.select_bundle(language="mix", count=4, intensity=3)
    assert len(mixed) == 4
    assert len({line.lang for line in mixed}) == 4, [line.id for line in mixed]

    # More lines than countries: the count still wins, languages start to repeat.
    big = selector.select_bundle(language="mix", count=20, intensity=3)
    assert len(big) == 20, len(big)
    assert len({line.id for line in big}) == 20


def test_output_strength_scales_the_prompt() -> None:
    assert lines.clamp_strength(-5) == 0
    assert lines.clamp_strength(57) == 57
    assert lines.clamp_strength(500) == 100
    assert lines.clamp_strength(None) == 100

    assert "拉满" in lines.strength_clause(100)
    assert "克制" in lines.strength_clause(0)
    assert "正常发挥" in lines.strength_clause(50)

    line = lines.LINES[0]
    assert "输出强度：100%" in lines.delivery_prompt(line, strength=100)
    assert "输出强度：20%" in lines.delivery_prompt(line, strength=20)
    # The safety rules survive any strength.
    assert lines.TAUNT_RULES.split("；")[0] in lines.delivery_prompt(line, strength=100)


def test_double_output_is_a_switch() -> None:
    line = lines.LINES[0]
    plain = lines.delivery_prompt(line, strength=100)
    assert "输出倍数" not in plain
    doubled = lines.delivery_prompt(line, strength=100, double=True)
    assert "输出倍数：×2" in doubled
    # Safety rules survive the double.
    assert lines.TAUNT_RULES.split("；")[0] in doubled


def test_multi_line_prompt_says_how_many_lines() -> None:
    japanese = lines.sample_lines(2, language="ja", limit=2)
    prompt = lines.delivery_prompt(japanese[0], extra=(japanese[1],))
    assert "连着用日语说2句" in prompt
    assert "不要中途换成别的语言" in prompt

    korean = lines.sample_lines(2, language="ko", limit=1)[0]
    mixed_prompt = lines.delivery_prompt(japanese[0], extra=(korean,))
    assert "2种不同的语言" in mixed_prompt


def test_situation_inference_works_in_all_languages() -> None:
    cases = {
        "游戏输了，好难受": "lose",
        "手滑按错键了": "clumsy",
        "你怎么这么慢啊": "slow",
        "猫娘还没到，等好久": "idle",
        "理理我嘛，好寂寞": "clingy",
        "我赢了！": "praise",
        "我就是个杂鱼": "zako",
        "I lost the game": "lose",
        "too slow, catgirl": "slow",
        "まだ来ないの？": "idle",
        "졌어...": "lose",
        "자코 같아": "zako",
        "perdí otra vez": "lose",
        "trop lent, sérieux": "slow",
        "noch nicht da": "idle",
        "опять проиграл": "lose",
        "แพ้อีกแล้ว": "lose",
        "chậm quá đi": "slow",
        "belum datang ya": "idle",
        "mírame un poco": "clingy",
    }
    for text, expected in cases.items():
        assert lines.infer_category(text) == expected, text
    assert lines.infer_category("") == "auto"
    assert lines.infer_category("完全无关的天气话题") == "auto"


def test_quiet_hours_supports_overnight_and_bad_input() -> None:
    assert lines.in_quiet_hours(datetime(2026, 1, 1, 23, 30), "23:00-08:00") is True
    assert lines.in_quiet_hours(datetime(2026, 1, 1, 7, 59), "23:00-08:00") is True
    assert lines.in_quiet_hours(datetime(2026, 1, 1, 8, 0), "23:00-08:00") is False
    assert lines.in_quiet_hours(datetime(2026, 1, 1, 12, 0), "23:00-08:00") is False
    assert lines.in_quiet_hours(datetime(2026, 1, 1, 12, 0), "12:00-13:00") is True
    for bad in ("", "nope", "25:00-08:00", "23:99-08:00", "08:00-08:00"):
        assert lines.in_quiet_hours(datetime(2026, 1, 1, 12, 0), bad) is False


def test_delivery_prompt_carries_line_meaning_tone_and_boundaries() -> None:
    line = next(item for item in lines.LINES if item.id == "ja-zako-01")
    prompt = lines.delivery_prompt(line, situation="游戏输了")
    assert line.text in prompt
    assert line.meaning in prompt
    assert line.romaji in prompt
    assert line.tone in prompt
    assert "{MASTER_NAME}" in prompt
    assert "游戏输了" in prompt
    assert "不许人身攻击" in prompt
    assert "不要解释" in prompt


def test_delivery_prompt_can_hide_romaji_and_translation() -> None:
    line = next(item for item in lines.LINES if item.id == "ja-zako-01")
    prompt = lines.delivery_prompt(line, include_romaji=False, include_translation=False)
    assert line.text in prompt
    assert line.romaji not in prompt
    assert line.meaning not in prompt


def test_normalize_config_clamps_and_types() -> None:
    cfg = lines.normalize_config({
        "default_language": "JP",
        "default_intensity": 99,
        "auto_taunt": "true",
        "auto_taunt_interval_minutes": 1,
        "auto_taunt_max_per_session": 999,
        "auto_taunt_category": "杂鱼",
        "quiet_hours": "23:00-08:00",
        "include_romaji": "false",
        "include_translation": 0,
    })
    assert cfg["default_language"] == "ja"
    assert cfg["default_intensity"] == 5
    assert cfg["auto_taunt"] is True
    assert cfg["auto_taunt_interval_minutes"] == 1
    assert cfg["auto_taunt_max_per_session"] == 50
    assert cfg["auto_taunt_category"] == "zako"
    assert cfg["include_romaji"] is False
    assert cfg["include_translation"] is False

    default = lines.normalize_config(None)
    assert default == lines.DEFAULT_CONFIG


def test_language_options_cover_twelve_languages_plus_mix() -> None:
    options = lines.language_options()
    assert [item["code"] for item in options] == [*lines.LANGUAGES, "mix"]
    for item in options:
        assert item["name"].strip()
        assert item["native"].strip()


def test_proactive_delivery_normalisation() -> None:
    assert lines.normalize_delivery("join") == "join"
    assert lines.normalize_delivery("read") == "join"
    assert lines.normalize_delivery("融入") == "join"
    assert lines.normalize_delivery("separate") == "separate"
    assert lines.normalize_delivery("respond") == "separate"
    assert lines.normalize_delivery("单独") == "separate"
    assert lines.normalize_delivery("nonsense") == "join"
    assert lines.normalize_delivery(None) == "join"
    cfg = lines.normalize_config({"proactive_delivery": "separate"})
    assert cfg["proactive_delivery"] == "separate"
    assert lines.normalize_config({})["proactive_delivery"] == "join"


def test_library_summary_filters_and_counts() -> None:
    data = lines.library_summary(language="ja", category="zako", limit=3)
    assert data["language"] == "ja"
    assert data["category"] == "zako"
    assert data["filtered"] == len([line for line in lines.LINES if line.lang == "ja" and line.category == "zako"])
    assert 1 <= len(data["samples"]) <= 3
    assert all(sample["language"] == "ja" for sample in data["samples"])
    assert data["by_language"]["ja"] >= 60


def test_payload_shapes() -> None:
    line = next(item for item in lines.LINES if item.id == "ko-zako-01")
    payload = lines.as_payload(line)
    assert payload["line_id"] == line.id
    assert payload["language"] == "ko"
    assert payload["text"] == line.text
    assert payload["translation_zh"] == line.meaning
    assert "romaji" not in payload


def test_effective_auto_interval() -> None:
    assert lines.effective_auto_interval_seconds(20) == 20 * 60
    assert lines.effective_auto_interval_seconds(0, host_interval_seconds=120) == 300
    assert lines.effective_auto_interval_seconds(0, host_interval_seconds=600) == 600
    assert lines.effective_auto_interval_seconds(0, host_interval_seconds=0) == 20 * 60
    assert lines.effective_auto_interval_seconds(0, host_interval_seconds=7200) == 3600
    assert lines.effective_auto_interval_seconds(0, host_interval_seconds=120, follow_host=False) == 20 * 60
    assert lines.effective_auto_interval_seconds(1) == 300


@pytest.mark.parametrize("language", ["auto", "ja", "zh", "en", "ko", "mix"])
def test_every_language_option_is_selectable(language: str) -> None:
    selector = lines.TauntSelector(rng=random.Random(9))
    line = selector.select(language=language, category="zako", intensity=2)
    assert line.lang in lines.LANGUAGES