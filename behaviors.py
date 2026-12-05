"""待机行为引擎（无 Qt 依赖）。仿 listening.py 范式：纯 stdlib、注入 now/rng 可离线单测。

四步选行为：条件过滤 → 冷却过滤 → 防连播 → 加权随机（含静默权重）。
内容全在 BEHAVIORS 表：加新行为/调权重只改表，不动引擎。
引擎不碰文件系统：frames 缺图由执行层过滤，全缺则退化为纯台词。
"""

import time
import random

from config import (IDLE_LINES, IMG_YAWN, IMG_SIT, IMG_TURN, IMG_BACK,
                    IMG_WAVE, IMG_SURPRISED, IMG_WORK)

ENGINE_VERSION = 1
SILENT_WEIGHT = 80   # 静默权重：行为权重和约 86，静默 80 → 每 tick 约 48% 抽中行为，与旧版持平
FRAME_MS = 700       # 执行层播帧序列每帧时长（毫秒）
DEFAULT_COOLDOWN = 300


class Behavior(object):
    """一个待机行为的声明式定义（内容 + 权重 + 冷却 + 触发条件）。"""

    def __init__(self, name, lines=(), frames=(), weight=10.0, cooldown=DEFAULT_COOLDOWN,
                 hours=None, min_mood=None, max_mood=None, min_affinity=None,
                 needs=(), once_per_day=False):
        self.name = name
        self.lines = tuple(lines)
        self.frames = tuple(frames)
        self.weight = float(weight)
        self.cool = float(cooldown)
        self.hours = hours
        self.min_mood = min_mood
        self.max_mood = max_mood
        self.min_affinity = min_affinity
        self.needs = tuple(needs)   # ctx 布尔键要求：thunder/rainy/notes/memory/mood_today
        self.once_per_day = bool(once_per_day)

    def matches(self, ctx):
        """声明式条件是否满足。ctx 键：hour/thunder/mood_value/affinity/notes_ok"""
        for k in self.needs:
            if not ctx.get(k):
                return False
        if self.hours is not None:
            h = ctx.get("hour")
            if h is None:
                return False
            h = int(h)
            s, e = self.hours
            if s <= e:            # 普通区间，如白天 (9, 18)：9 <= h < 18
                if not (s <= h < e):
                    return False
            else:                 # 跨午夜区间，如夜间 (21, 7)：h >= 21 or h < 7
                if not (h >= s or h < e):
                    return False
        if self.min_mood is not None and (ctx.get("mood_value") is None or
                                          ctx.get("mood_value") < self.min_mood):
            return False
        if self.max_mood is not None and (ctx.get("mood_value") is None or
                                          ctx.get("mood_value") >= self.max_mood):
            return False
        if self.min_affinity is not None and (ctx.get("affinity") is None or
                                              ctx.get("affinity") < self.min_affinity):
            return False
        return True


class BehaviorEngine(object):
    """加权随机行为选择器：条件 → 冷却 → 防连播 → 加权抽取（含静默）。

    冷却/防连播/每日限一次的状态都在内存里（重启清零，可接受）。
    """

    def __init__(self, behavior_table=None):
        self._table = tuple(behavior_table) if behavior_table is not None else BEHAVIORS
        self._last_fired = {}   # name -> 上次触发的时间戳（冷却）
        self._last_name = ""    # 上一个抽中的行为（防连播）
        self._last_line = {}    # name -> 上次台词（池>1 不连说同一句）
        self._fired_day = {}    # name -> "YYYY-MM-DD"（once_per_day）
        self._fired_today = ""  # 日期缓存（跨日清 _fired_day）

    def reset(self):
        """清空全部冷却/防连播/每日状态（探针用）。"""
        self._last_fired.clear()
        self._last_name = ""
        self._last_line.clear()
        self.reset_days()

    def reset_days(self):
        self._fired_day.clear()

    def _today(self, now):
        try:
            return time.strftime("%Y-%m-%d", time.localtime(now))
        except Exception:
            return ""

    def _pick_line(self, b, rng):
        """从台词池抽一句，池>1 时避免与上次重复。"""
        pool = b.lines
        if not pool:
            return ""
        line = rng.choice(pool)
        last = self._last_line.get(b.name)
        if len(pool) > 1 and line == last:
            line = rng.choice(pool)
            if line == last:
                line = pool[(pool.index(last) + 1) % len(pool)]
        self._last_line[b.name] = line
        return line

    def tick(self, ctx, now=None, rng=None):
        """空闲抽签入口。返回 {"name","line","frames"} 或 None（静默/无候选）。

        ctx 键：hour / thunder / mood_value / affinity / notes_ok；
        now 注入时间戳（None=time.time()），rng 注入随机源（None=random）。
        """
        if now is None:
            now = time.time()
        if rng is None:
            rng = random
        today = self._today(now)
        if today != self._fired_today:
            self._fired_today = today
            self._fired_day.clear()
        cands = []
        for b in self._table:
            if b.name == self._last_name:
                continue    # 防连播：上一个行为这次不抽
            if not b.matches(ctx):
                continue
            if now - self._last_fired.get(b.name, 0.0) < b.cool:
                continue    # 冷却中
            if b.once_per_day and self._fired_day.get(b.name) == today:
                continue
            cands.append(b)
        if not cands:
            self._last_name = ""    # 静默后防连播记忆清零：否则候选被防连播挡空时会永久死锁
            return None
        # 加权随机（静默权重排第一，抽中即返回 None）
        weights = [SILENT_WEIGHT] + [b.weight for b in cands]
        total = float(sum(weights))
        winner = rng.random() * total
        acc = 0.0
        chosen = None
        for i, w in enumerate(weights):
            acc += w
            if winner < acc:
                chosen = None if i == 0 else cands[i - 1]
                break
        if chosen is None:
            self._last_name = ""    # 同上：抽中静默也算没演过，防连播记忆清零
            return None
        # 记账：冷却时间戳 / 防连播 / 每日限一次
        self._last_fired[chosen.name] = now
        self._last_name = chosen.name
        self._fired_day[chosen.name] = today
        return {"name": chosen.name, "line": self._pick_line(chosen, rng),
                "frames": chosen.frames}


# ---- 台词池（风格照 config.IDLE_LINES：称呼"幸歌"、语气～、世界观：丰裕之角/爷爷） ----

YAWN_LINES = (
    "唔哇…好困呀…幸歌你也要早点睡哦…",
    "（揉眼睛）唔…麟的眼皮在打架了…",
    "哈欠——幸歌还在忙吗？麟的眼睛有点睁不开啦…",
)

SIT_LINES = (
    "（在桌角坐下）呼…站了一上午，坐会儿～",
    "（盘起尾巴坐下）幸歌忙你的，麟安安静静陪着你。",
    "嘿嘿，这个角落视线刚刚好，麟就坐这儿啦。",
)

SURPRISED_LINES = (
    "咦？！刚才那是什么声音？",
    "（耳朵猛地竖起来）唔？！麟好像听到了什么！",
    "哇！？吓麟一跳……哦，原来没什么。",
)

WAVE_LINES = (
    "幸歌回来啦～麟一直在这里等你哦！",
    "（用力挥手）幸歌～这边这边！",
    "嗨～幸歌今天也辛苦啦，麟给你把电量充满（挥尾巴）",
)

LOOK_LINES = (
    "（转身张望）唔？丰裕之角的方向好像有什么动静……",
    "（背过身又转回来）呼……没什么，就是想动一动。",
    "（看看窗外）今天的世界也好新鲜呀。",
)

THUNDER_LINES = (
    "呜…打雷好可怕…幸歌可以握着麟的手吗？",
    "（尾巴炸毛）轰隆隆的好吓人……麟要贴着幸歌。",
    "（缩成一团）麟才不怕呢…好吧，其实有一点点怕…",
)

SAD_LINES = (
    "（耳朵耷拉）今天…有点提不起劲呢。",
    "（尾巴垂着）唔…说不清为什么，心里闷闷的。",
    "（小声）幸歌…可以摸摸麟的头吗，就一下。",
)

LOVE_LINES = (
    "（蹭蹭屏幕）幸歌幸歌！麟最喜欢你啦！",
    "嘿嘿，幸歌的视线是不是离不开麟啦？",
    "（抱着尾巴转圈）好感度攒到这么多，都是幸歌的功劳！",
)

WORK_LINES = (
    "幸歌加油！麟在旁边乖乖陪你工作～",
    "（摆出认真的表情）麟也在努力…陪着你！",
    "嘘——麟小声一点，不打扰幸歌专注。",
)

RAIN_LINES = (
    "（趴在玻璃边看雨）下雨了呢…雨声好适合发呆呀。",
    "唔…外面在下雨，幸歌出门要记得带伞哦！",
    "（听雨声）滴答滴答…麟最喜欢这种安静的雨了～",
)

MOOD_ECHO_LINES = (
    "（凑近一点）今天有好好记录心情吗？麟都记在小本本里啦。",
    "唔…麟会好好收着你今天的心情，无论好坏都一起。",
    "（轻轻拍拍）今天辛苦啦，情绪都交给麟保管～",
)

HUM_LINES = (
    "（小声哼歌）♪ 啦啦啦～♪（被发现后耳朵红了）",
    "哼♪ 哼♪（尾巴跟着节奏摇）",
    "（哼着故乡的调子）这是丰裕之角的歌哦，幸歌想学吗？",
)

MEMORY_LINES = (
    "麟翻了自己的小日记…{date} 那天写过：「{text}」嘿嘿，那时候也很有趣呢。",
    "唔，麟想起来啦！{date} 的日记里写着：「{text}」……时间过得好快呀。",
    "（从口袋里掏出小本本）{date} 那天的记录：「{text}」麟一直记得哦～",
)


# ---- 行为表：weight 权重 / cooldown 冷却秒 / hours 时段 / 数值与天气门槛 ----

BEHAVIORS = (
    Behavior("wag", weight=30, cooldown=90),
    Behavior("idle_chat", lines=IDLE_LINES, weight=10, cooldown=300),
    Behavior("random_note", weight=8, cooldown=600, needs=("notes_ok",)),
    Behavior("yawn_stretch", lines=YAWN_LINES, frames=(IMG_YAWN,), weight=6,
             cooldown=1800, hours=(21, 7)),
    Behavior("sit_down", lines=SIT_LINES, frames=(IMG_SIT, IMG_TURN), weight=5, cooldown=1200),
    Behavior("surprised_peek", lines=SURPRISED_LINES, frames=IMG_SURPRISED, weight=4, cooldown=1800),
    Behavior("wave_greet", lines=WAVE_LINES, frames=(IMG_WAVE,), weight=4, cooldown=3600),
    Behavior("look_around", lines=LOOK_LINES, frames=(IMG_BACK, IMG_TURN), weight=3, cooldown=900),
    Behavior("thunder_shiver", lines=THUNDER_LINES, weight=25, cooldown=600, needs=("thunder",)),
    Behavior("weather_talk", lines=RAIN_LINES, weight=10, cooldown=7200, needs=("rainy",)),
    Behavior("mood_reflect", lines=MOOD_ECHO_LINES, weight=6, cooldown=21600, needs=("mood_today",)),
    Behavior("song_hum", lines=HUM_LINES, weight=4, cooldown=10800),
    Behavior("memory_flash", lines=MEMORY_LINES, weight=6, cooldown=86400,
             needs=("memory_ok",), once_per_day=True),
    Behavior("coin_report", weight=3, cooldown=14400),
    Behavior("sad_extra", lines=SAD_LINES, weight=8, cooldown=900, max_mood=40),
    Behavior("love_act", lines=LOVE_LINES, weight=8, cooldown=900, min_affinity=120),
    Behavior("work_along", lines=WORK_LINES, frames=(IMG_WORK,), weight=3, cooldown=2400,
             hours=(9, 18)),
)
