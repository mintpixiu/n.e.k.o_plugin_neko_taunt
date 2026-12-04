import {
  Button,
  Card,
  Inline,
  NumberInput,
  Page,
  RefreshButton,
  SegmentedControl,
  Select,
  Slider,
  Stack,
  StatusBadge,
  Switch,
  Text,
  Tip,
  useEffect,
  useLocalState,
  useRef,
  useToast,
} from "@neko/plugin-ui"
import type { HostedAction, PluginSurfaceProps } from "@neko/plugin-ui"

/**
 * Control panel for the 杂鱼等级 (taunt intensity).
 *
 * One job only: pick level 1 / 2 / 3 and show what that level sounds like.
 * Everything durable lives in Python — this file only renders props.state and
 * calls the single exposed action (`taunt_set_intensity`).
 */

type SampleLine = {
  line_id?: string
  text?: string
  translation_zh?: string
  romaji?: string
  language_name?: string
  category_name?: string
  tone?: string
  intensity?: number
}

type LanguageOption = {
  code?: string
  name?: string
  native?: string
}

type PanelState = {
  intensity?: number
  min_intensity?: number
  max_intensity?: number
  intensity_name?: string
  taunt_count?: number
  multi_line?: boolean
  min_count?: number
  max_count?: number
  default_language?: string
  languages?: LanguageOption[]
  language?: string
  language_name?: string
  language_native?: string
  sample?: SampleLine | null
  samples?: SampleLine[]
  library_total?: number
  by_language?: Record<string, number>
  auto_taunt?: boolean
}

// Fallbacks keep the panel readable even before any i18n bundle is loaded.
const LEVEL_FALLBACK: Record<number, string> = {
  1: "轻飘飘",
  2: "标准雌小鬼",
  3: "更欠揍",
  4: "更毒舌",
  5: "极限玩闹",
}

const LEVEL_HINT_FALLBACK: Record<number, string> = {
  1: "只撒撒娇、拖个长音，杀伤力最低。",
  2: "标准雌小鬼：杂鱼♡ 的味道刚刚好。",
  3: "更欠揍一些，但仍然只是玩闹。",
  4: "嘴更欠，但不会真的伤人。",
  5: "最欠揍的玩闹档，依旧不越界。",
}

export default function TauntLevelPanel(props: PluginSurfaceProps<PanelState>) {
  const { t } = props
  const toast = useToast()
  const state: PanelState = props.state || {}
  const actions: HostedAction[] = Array.isArray(props.actions) ? props.actions : []
  const samples: SampleLine[] = Array.isArray(state.samples) ? state.samples : []
  const current = typeof state.intensity === "number" ? state.intensity : 2
  const maxLevel =
    typeof state.max_intensity === "number" && state.max_intensity > 0 ? state.max_intensity : 5
  const [sampleIndex, setSampleIndex] = useLocalState<number>("tauntSampleIndex", 0)
  const [busyLanguage, setBusyLanguage] = useLocalState<boolean>("tauntBusyLanguage", false)
  const [busyCount, setBusyCount] = useLocalState<boolean>("tauntBusyCount", false)
  const [busyMulti, setBusyMulti] = useLocalState<boolean>("tauntBusyMulti", false)

  const setLevel = actions.find((action) => action.id === "taunt_set_intensity")
  const setLanguage = actions.find((action) => action.id === "taunt_set_language")
  const setCount = actions.find((action) => action.id === "taunt_set_count")
  const setMulti = actions.find((action) => action.id === "taunt_set_multi")
  const index = samples.length > 0 ? sampleIndex % samples.length : 0
  const sample = samples.length > 0 ? samples[index] : state.sample || null
  const currentCount = typeof state.taunt_count === "number" && state.taunt_count > 0 ? state.taunt_count : 1
  const maxCount = typeof state.max_count === "number" && state.max_count > 1 ? state.max_count : 30
  // The switch is optimistic: it flips immediately on click and only reverts
  // if the backend call fails, so it always behaves like a real on/off toggle
  // even when props.actions does not list the action.
  const multiSaved = state.multi_line === true
  const [multiDraft, setMultiDraft] = useLocalState<boolean | null>("tauntMultiDraft", null)
  const multiOn = typeof multiDraft === "boolean" ? multiDraft : multiSaved
  const [countDraft, setCountDraft] = useLocalState<number>("tauntCountDraft", currentCount)

  const currentLanguage =
    typeof state.default_language === "string" && state.default_language
      ? state.default_language
      : "ja"
  const languages = Array.isArray(state.languages) ? state.languages : []
  const languageOptions = languages.map((item) => {
    const code = item.code || ""
    const native = item.native || code
    const name = item.name || ""
    return {
      value: code,
      label: native && name && name !== native ? native + " · " + name : native || name || code,
    }
  })
  const currentLanguageLabel =
    state.language_native && state.language_name && state.language_native !== state.language_name
      ? state.language_native + " · " + state.language_name
      : state.language_native || state.language_name || currentLanguage

  // Five fixed levels shown as a percentage bar: 20/40/60/80/100%.
  // Continuous drag, fixed levels: the thumb follows the pointer smoothly and
  // the *setting* is the nearest of the five fixed levels.  Nothing is written
  // back into the slider state, so it can be slid back and forth without
  // snapping.
  const [levelDraft, setLevelDraft] = useLocalState<number>("tauntLevelDraft", current)
  const rawLevel = Math.max(1, Math.min(maxLevel, Number(levelDraft) || current))
  const shownLevel = Math.max(1, Math.min(maxLevel, Math.round(rawLevel)))
  // 0% = level 1, 100% = level 5, continuous while dragging.
  const shownPercent = Math.max(
    0,
    Math.min(100, Math.round(((rawLevel - 1) / Math.max(1, maxLevel - 1)) * 100)),
  )
  const appliedLevel = useRef<number>(current)

  const levelOptions = Array.from({ length: maxLevel }, (_, index) => index + 1).map((level) => ({
    value: level,
    label: t("panel.level." + level, { defaultValue: LEVEL_FALLBACK[level] }),
  }))

  function pickLevel(level: number) {
    // Buttons snap exactly onto a fixed level.
    setLevelDraft(Math.max(1, Math.min(maxLevel, Math.round(level))))
  }

  function dragLevel(value: number) {
    // Keep the raw (fractional) position so the thumb moves continuously.
    setLevelDraft(Math.max(1, Math.min(maxLevel, Number(value) || 1)))
  }

  useEffect(() => {
    if (shownLevel === appliedLevel.current) return
    // Let the thumb travel freely; commit once the drag settles.  The timer
    // only delays the call, it never writes back into the slider state, so the
    // knob cannot snap backwards mid-drag.
    const timer = setTimeout(() => {
      void applyLevel(shownLevel)
    }, 350)
    return () => clearTimeout(timer)
  }, [shownLevel])

  async function applyLevel(next: number) {
    const level = Math.max(1, Math.min(maxLevel, Math.round(Number(next) || 1)))
    if (!Number.isFinite(level) || level === appliedLevel.current) return
    if (!setLevel) {
      toast.error(t("panel.noAction", { defaultValue: "这个面板没有可用的调整动作。" }))
      return
    }
    appliedLevel.current = level
    try {
      await props.api.call("taunt_set_intensity", { intensity: level })
      await props.api.refresh()
      toast.success(t("panel.applied", { defaultValue: "杂鱼等级已更新。" }))
    } catch (error) {
      appliedLevel.current = current
      toast.error(t("panel.failed", { defaultValue: "调整失败，请稍后再试。" }))
    }
  }

  function nextSample() {
    if (samples.length <= 1) return
    setSampleIndex((index + 1) % samples.length)
  }

  async function applyLanguage(next: string) {
    const code = String(next || "")
    if (!code || code === currentLanguage || busyLanguage) return
    if (!setLanguage) {
      toast.error(t("panel.noAction", { defaultValue: "这个面板没有可用的调整动作。" }))
      return
    }
    setBusyLanguage(true)
    try {
      await props.api.call("taunt_set_language", { language: code })
      await props.api.refresh()
      toast.success(t("panel.languageApplied", { defaultValue: "嘲讽语言已更新。" }))
    } catch (error) {
      toast.error(t("panel.failed", { defaultValue: "调整失败，请稍后再试。" }))
    } finally {
      setBusyLanguage(false)
    }
  }

  async function applyCount() {
    if (!multiOn) {
      toast.info(t("panel.multiNeeded", { defaultValue: "先打开「一次说多句」开关。" }))
      return
    }
    const wanted = Math.max(1, Math.min(maxCount, Math.round(Number(countDraft) || 1)))
    if (wanted === currentCount || busyCount) return
    if (!setCount) {
      toast.error(t("panel.noAction", { defaultValue: "这个面板没有可用的调整动作。" }))
      return
    }
    setBusyCount(true)
    try {
      await props.api.call("taunt_set_count", { count: wanted })
      await props.api.refresh()
      toast.success(t("panel.countApplied", { defaultValue: "每次句数已更新。" }))
    } catch (error) {
      toast.error(t("panel.failed", { defaultValue: "调整失败，请稍后再试。" }))
    } finally {
      setBusyCount(false)
    }
  }

  async function applyMulti(next: boolean) {
    if (busyMulti || next === multiOn) return
    setMultiDraft(next)
    setBusyMulti(true)
    try {
      await props.api.call("taunt_set_multi", { enabled: next })
      await props.api.refresh()
      toast.success(
        next
          ? t("panel.multiOn", { defaultValue: "已开启：一次说多句。" })
          : t("panel.multiOff", { defaultValue: "已关闭：只回一句。" }),
      )
    } catch (error) {
      setMultiDraft(multiSaved)
      toast.error(t("panel.failed", { defaultValue: "调整失败，请稍后再试。" }))
    } finally {
      setBusyMulti(false)
    }
  }

  return (
    <Page
      title={t("panel.title", { defaultValue: "杂鱼等级" })}
      subtitle={t("panel.subtitle", { defaultValue: "决定猫娘骂你有多欠揍。" })}
    >
      <Stack gap={12}>
        <Card title={t("panel.levelCard", { defaultValue: "强度" })}>
          <Stack gap={8}>
            <Inline justify="space-between" align="center">
              <StatusBadge
                tone="primary"
                label={
                  shownLevel +
                  " · " +
                  t("panel.level." + shownLevel, {
                    defaultValue: LEVEL_FALLBACK[shownLevel] || "",
                  })
                }
              />
              <Text>{shownPercent + "%"}</Text>
            </Inline>
            <Stack gap={2}>
              <Slider
                value={rawLevel}
                min={1}
                max={maxLevel}
                step={0.02}
                disabled={!setLevel}
                onChange={(value) => {
                  dragLevel(Number(value))
                }}
              />
              <Inline justify="space-between">
                {levelOptions.map((option) => (
                  <Text key={String(option.value)}>{String(option.value)}</Text>
                ))}
              </Inline>
            </Stack>
            <SegmentedControl
              value={shownLevel}
              options={levelOptions}
              disabled={!setLevel}
              onChange={(value) => {
                pickLevel(Number(value))
              }}
            />
            <Text>
              {t("panel.level." + shownLevel + ".hint", {
                defaultValue: LEVEL_HINT_FALLBACK[shownLevel] || "",
              })}
            </Text>
          </Stack>
        </Card>

        <Card title={t("panel.languageCard", { defaultValue: "嘲讽语言" })}>
          <Stack gap={8}>
            <Select
              value={currentLanguage}
              options={languageOptions}
              disabled={busyLanguage || !setLanguage || languageOptions.length === 0}
              onChange={(value) => {
                void applyLanguage(value)
              }}
            />
            <Stack gap={4}>
              <StatusBadge tone="info" label={currentLanguageLabel} />
              <Text>
                {currentLanguage === "mix"
                  ? t("panel.mixHint", {
                      defaultValue: "混合语言：以日语为主（约 35%），随机混入其余 11 种。",
                    })
                  : t("panel.languageHint", {
                      defaultValue: "选一种语言；也可以选「混合语言」让猫娘随机换语言。",
                    })}
              </Text>
            </Stack>
          </Stack>
        </Card>

        <Card title={t("panel.countCard", { defaultValue: "每次说几句" })}>
          <Stack gap={8}>
            <Inline justify="space-between" align="center">
              <Switch
                checked={multiOn}
                disabled={busyMulti}
                label={t("panel.multiLabel", { defaultValue: "一次说多句" })}
                onChange={(checked) => {
                  void applyMulti(Boolean(checked))
                }}
              />
              <StatusBadge
                tone={multiOn ? "success" : "default"}
                label={
                  multiOn
                    ? t("panel.multiEnabled", { defaultValue: "已开启" })
                    : t("panel.multiDisabled", { defaultValue: "已关闭" })
                }
              />
            </Inline>
            <NumberInput
              value={countDraft}
              min={1}
              max={maxCount}
              step={1}
              disabled={!multiOn || busyCount}
              onChange={(value) =>
                setCountDraft(Math.max(1, Math.min(maxCount, Math.round(Number(value) || 1))))
              }
            />
            <Stack gap={4}>
              <Button
                disabled={!multiOn || countDraft === currentCount || busyCount}
                onClick={() => {
                  void applyCount()
                }}
              >
                {t("panel.countApply", { defaultValue: "应用" })}
              </Button>
              <StatusBadge
                tone="default"
                label={multiOn ? currentCount + " 句" : t("panel.oneLine", { defaultValue: "1 句" })}
              />
              <Text>
                {t("panel.countHint", {
                  defaultValue:
                    "打开开关后按句数输出（1-30）：指定语言就重复该语言；混合语言每句一个国家，超过 12 句后循环。主动搭话也按这个数量。",
                })}
              </Text>
            </Stack>
          </Stack>
        </Card>

        <Card title={t("panel.previewCard", { defaultValue: "这个等级会说成这样" })}>
          <Stack gap={8}>
            {sample ? (
              <Stack gap={4}>
                <Text>{sample.text}</Text>
                {sample.translation_zh ? <Text>{sample.translation_zh}</Text> : null}
                {sample.romaji ? <Text>{sample.romaji}</Text> : null}
                <Stack gap={4}>
                  {sample.language_name ? (
                    <StatusBadge tone="info" label={sample.language_name} />
                  ) : null}
                  {sample.category_name ? (
                    <StatusBadge tone="default" label={sample.category_name} />
                  ) : null}
                </Stack>
              </Stack>
            ) : (
              <Text>{t("panel.noSample", { defaultValue: "这个等级暂时没有示例。" })}</Text>
            )}
            <Button disabled={samples.length <= 1} onClick={nextSample}>
              {t("panel.nextSample", { defaultValue: "换一句看看" })}
            </Button>
          </Stack>
        </Card>

        <Tip>
          {t("panel.boundary", {
            defaultValue:
              "三个等级都只是玩闹式嘲讽：没有人身攻击、外貌羞辱、性暗示或威胁。说一句「别骂了」就会停。",
          })}
        </Tip>

        <RefreshButton label={t("panel.refresh", { defaultValue: "刷新" })} />
      </Stack>
    </Page>
  )
}
