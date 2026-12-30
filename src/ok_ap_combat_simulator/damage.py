"""单目标期望伤害。技能描述给出合计倍率，按键不等于伤害段。"""

import heapq
from collections import Counter
from dataclasses import asdict, dataclass, field
from itertools import count
from math import isfinite

from .game_data import ELEMENTS, KINDS, current_data, skill_frame, skills, switch_frame


@dataclass(frozen=True)
class Panel:
    atk: float = 100
    crit: float = 0
    crit_bonus: float = 0.5
    base_hp: float = 0
    bonus: float = 0
    penetration: float = 0
    overload: float = 0
    level: int = 10
    interval: float = 0.20
    q_pct: float | None = None
    frame_limited_normals: bool = False
    stagger_multiplier: float = 1.0

    def __post_init__(self):
        if (
            not isinstance(self.frame_limited_normals, bool)
            or type(self.stagger_multiplier) not in (int, float)
            or not all(isfinite(x) and x >= 0 for x in asdict(self).values() if x is not None)
            or not 0 <= self.crit <= 1
            or not self.interval
            or not isinstance(self.level, int)
            or not 1 <= self.level <= 12
        ):
            raise ValueError("角色面板或技能等级无效")


@dataclass(frozen=True)
class Target:
    defense_ratio: float = 0
    resistance: float = 0
    broken_multiplier: float = 1
    unit: int = 0
    collision: int = 0
    overload_pct: float | None = None
    element_multipliers: dict[str, float] = field(default_factory=dict)

    def __post_init__(self):
        if (
            not isinstance(self.element_multipliers, dict)
            or any(k not in ELEMENTS.values() for k in self.element_multipliers)
            or any(
                type(x) not in (float, int) or not isfinite(x) or x < 0
                for x in (
                    self.defense_ratio,
                    self.resistance,
                    self.broken_multiplier,
                    self.unit,
                    self.collision,
                    self.overload_pct if self.overload_pct is not None else 0,
                    *self.element_multipliers.values(),
                )
            )
            or self.resistance > 1
            or str(self.collision) not in current_data()["weakness"]["0"]
        ):
            raise ValueError("目标参数无效")


class Settlement:
    def __init__(self, r):
        self.r = r
        spec = r.spec
        self.panels = {n: Panel(**spec.panels.get(n, {})) for n in spec.team}
        self.target = Target(**spec.target)
        self.limit = spec.duration
        if not isfinite(self.limit) or self.limit <= 0:
            raise ValueError("仿真时长必须为正数")
        self.now = 0.0
        self.front = spec.team[0]
        self.broken = spec.initial_boss_broken
        self.windows = []
        self.latest = {}
        self.hits = []
        self.pending = []
        self.seq = count()
        self.missing = Counter()
        self.reactions = []
        self.coffin = 0
        self.coffin_end = 0
        self.impacts = 0
        self.cath_until = 0
        self.states = {}
        self.dropped = Counter()

    def sync_states(self):
        # 资源状态只记录时间，不再乘一次伤害。
        labels = {
            "courage": "勇毅",
            "spear_window": "投枪增幅窗口",
            "charged": "蓄电",
            "bright": "璀璨",
            "bond": "与君结缘",
            "enhanced": "阴阳聚气",
            "cat": "喵喵连击",
            "infinite": "无限弹药",
            "mitty": "米蒂·回能",
            "pursuit": "法兰塔·追击窗口",
        }
        for k, label in labels.items():
            end = self.r.until.get(k, 0)
            if self.states.get(k, 0) == end:
                continue
            self.states[k] = end
            if end > self.now:
                self.buff(label, "state", 0, end - self.now)
            elif self.active(label):
                self.latest[label]["end"] = self.now

    def values(self, n, key):
        return skills(n)[key]["levels"][str(self.panels[n].level)]

    def later(self, delay, func, *args):
        heapq.heappush(self.pending, (round(self.now + delay, 9), next(self.seq), func, args))

    def advance(self, t):
        while self.pending and self.pending[0][0] <= min(t, self.limit) + 1e-9:
            self.now, _, func, args = heapq.heappop(self.pending)
            if self.now < self.limit:
                func(*args)
        self.now = round(t, 9)

    def active(self, key):
        return key in self.latest and self.latest[key]["end"] > self.now

    def buff(self, key, stat, value, duration, owner="team", elements="", kind="", cap=1, add=1, broken=False):
        if self.now >= self.limit:
            return
        layers = 0
        if self.active(key):
            prev = self.latest[key]
            layers = prev["layers"]
            prev["end"] = self.now
        row = {
            "key": key,
            "start": self.now,
            "end": min(self.limit, self.now + duration),
            "stat": stat,
            "value": value,
            "owner": owner,
            "elements": elements,
            "kind": kind,
            "layers": min(cap, layers + add),
            "broken_only": broken,
        }
        self.windows.append(row)
        self.latest[key] = row

    def boss(self, broken):
        if broken == self.broken:
            return
        self.broken = broken
        if broken:
            self.buff("破防", "break", 0, self.limit)
            if self.now < self.cath_until:
                self.buff("姬瑟贝露·破防攻击", "atk", self.values("Cathbelle", "r")[1] / 100, 15)
                self.cath_until = 0
        else:
            for k in ("破防", "趁胜追击"):
                if self.active(k):
                    self.latest[k]["end"] = self.now

    def hit(self, n, key, element, pct, label="", kind="", boost=0, *, _scheduled: bool = False):
        if self.now >= self.limit:
            return
        if (
            not _scheduled
            and getattr(self.r.spec, "multi_hit_frames", False)
            and key in ("e", "r")
            and kind not in ("overload", "true", "summon")
        ):
            hit_secs = skill_frame(n, key).get("hit_secs") or ()
            if len(hit_secs) >= 2:
                per_pct = pct / len(hit_secs)
                for offset in hit_secs:
                    if offset <= 1e-9:
                        self._settle_hit(n, key, element, per_pct, label, kind, boost)
                    else:
                        self.later(offset, self._settle_hit, n, key, element, per_pct, label, kind, boost)
                return
            if len(hit_secs) == 1 and hit_secs[0] > 1e-9:
                self.later(hit_secs[0], self._settle_hit, n, key, element, pct, label, kind, boost)
                return
        self._settle_hit(n, key, element, pct, label, kind, boost)

    def _settle_hit(self, n, key, element, pct, label="", kind="", boost=0):
        if self.now >= self.limit:
            return
        kind = kind or key
        p = self.panels[n]
        t = self.target
        b = Counter()
        used = {}
        for k, w in self.latest.items():
            if not self.active(k) or (w["broken_only"] and not self.broken):
                continue
            if w["owner"] not in ("team", n) and not (w["owner"] == "front" and n == self.front):
                continue
            if (w["elements"] and element not in w["elements"]) or (w["kind"] and kind != w["kind"]):
                continue
            stat = w["stat"]
            if stat == "state" or (kind == "true" and stat != "atk"):
                continue
            if kind == "overload" and stat in ("crit", "crit_bonus", "regular"):
                continue
            if stat == "overload" and kind != "overload":
                continue
            b[stat] += w["value"] * w["layers"]
            used[k] = w["layers"]
        base = p.atk * pct / 100
        factors = {"attack": 1 + b["atk"]}
        if kind != "true":
            ratios = current_data()["weakness"]
            weakness = ratios.get(str(t.unit), ratios["0"])[str(t.collision)]
            factors.update(
                bonus=1 + p.bonus + b["bonus"] + boost,
                vulnerability=1 + b["taken"] + b["regular"],
                defense=1 / (1 + t.defense_ratio * max(0, 1 - b["shred"]) * max(0, 1 - p.penetration - b["pen"])),
                resistance=1 - t.resistance,
                weakness=weakness,
                broken=t.broken_multiplier if self.broken else 1,
            )
            if element in t.element_multipliers:
                factors["element"] = t.element_multipliers[element]
            if kind == "overload":
                factors["overload"] = (1 + b["overload"]) * (1.2 if n == "Morwyn" else 1)
            else:
                factors["crit"] = 1 + min(1, p.crit + b["crit"]) * (p.crit_bonus + b["crit_bonus"])
        amount = base
        for x in factors.values():
            amount *= x
        self.hits.append(
            {
                "t": self.now,
                "char": n,
                "action": label or key,
                "skill": skills(n).get(key, {}).get("id"),
                "kind": kind,
                "element": element,
                "pct": pct,
                "base": base,
                "amount": amount,
                "broken": self.broken,
                "buffs": used,
                "factors": factors,
            }
        )

    def spent(self, n, key):
        if self.now >= self.limit:
            return
        for elem, used in self.r.spent.items():
            if not used:
                continue
            times = used if n in ("Cathbelle", "TushanXiaoyu") else 1
            self.reactions.append({"t": self.now, "char": n, "element": elem, "marks": used, "count": times})
            if self.target.overload_pct is None:
                self.missing["超限倍率未配置"] += times
            else:
                for _ in range(times):
                    self.hit(n, key, ELEMENTS[elem], self.target.overload_pct, "超限", "overload")
            if n in ("Cathbelle", "Faridah", "Abby"):
                self.buff("趁胜追击", "regular", 0.10, self.limit, cap=6, add=used, broken=True)

    def switch(self, n, key):
        if n not in KINDS:
            self.missing[n + key] += 1
            return
        v = self.values(n, key)
        if KINDS[n][4]:
            self.hit(n, key, KINDS[n][4], v[0] * (11 if n == "Mitty" else 1))
        delay = (
            switch_frame(n, "exit").get("effect_at", 0.0)
            if (key == "exit" and getattr(self.r.spec, "exit_buff_delay", False))
            else 0.0
        )
        if n == "Starborn":
            if delay > 0:
                self.later(delay, self.buff, "星临者·离场", "atk", v[0] / 100, 24)
            else:
                self.buff("星临者·离场", "atk", v[0] / 100, 24)
        if n == "Anais":
            if delay > 0:
                self.later(delay, self.buff, "艾妮丝·离场", "atk", 0.08, 24, self.front)
            else:
                self.buff("艾妮丝·离场", "atk", 0.08, 24, self.front)
        if n == "Luruka":
            for i in range(1, 7):
                self.later(
                    2 * i,
                    self.buff,
                    "活力之灵",
                    "crit_bonus",
                    min(0.30, 0.15 + int(self.panels[n].base_hp / 1000) * 0.01),
                    24,
                )
        if n == "TushanXiaoyu":
            self.fate()
        self.spent(n, key)

    def fate(self):
        self.buff("小玉·攻击", "atk", 0.04, 8, "TushanXiaoyu", cap=4)

    def heat(self, layers):
        self.buff("红温·暴击", "crit", 0.04, 22, "Ruby", cap=6, add=layers)
        self.buff("红温·普攻", "bonus", 0.04, 22, "Ruby", kind="normal", cap=6, add=layers)

    def upgrade(self, level):
        if level <= self.coffin:
            return
        self.coffin = level
        per = min(0.1, 0.05 + int(self.panels["LanXiangzi"].overload / 240) * 0.01)
        self.buff("木棺·全属性", "bonus", per, 24, cap=3)

    def tick_coffin(self, end):
        if end != self.coffin_end:
            return
        n = "LanXiangzi"
        v = self.values(n, "e")
        self.hit(n, "e", "暗", v[self.coffin], "木棺", "summon")
        if self.coffin == 3:
            self.hit(n, "e", "冰", v[4], "冲击", "summon")
            self.impacts += 1
            if not self.impacts % 2:
                self.r.grant("ice")

    def cast(self, n, key, second):
        if self.now >= self.limit:
            return
        if key == "q" and self.panels[n].q_pct is not None:
            self.hit(n, key, "未指定", self.panels[n].q_pct, "Q·自定义")
            return
        if key == "q" or n not in KINDS:
            self.missing[n + "." + key] += 1
            return
        r = self.r
        e = key == "e"
        v = self.values(n, key)
        p = self.panels[n]
        if n == "Ruby" and not e:
            self.heat(6)
        if n == "TushanXiaoyu" and not e:
            self.fate()
        if n != "Maple" or not e or second:
            boost = v[2] / 100 if n == "Peipei" and not e and max(r.marks["earth"], r.marks["light"]) >= 2 else 0
            self.hit(n, key, KINDS[n][2 if e else 3], v[0], boost=boost)
        self.spent(n, key)
        if n == "Peipei":
            self.hit(n, key, "光", v[1])
        elif n == "LanXiangzi":
            if self.now >= self.coffin_end:
                self.coffin = 0
                self.impacts = 0
                self.coffin_end = self.now + 18
                self.upgrade(1 if e else 2)
                if not e:
                    self.hit(n, key, "冰", v[1], "木棺降临")
                for i in range(1, 7):
                    self.later(i * 3, self.tick_coffin, self.coffin_end)
            else:
                self.upgrade(min(3, self.coffin + 1) if e else 3)
            if not e:
                self.buff("兰香子·全队增伤", "bonus", v[2] / 100, 24)
        elif n == "Cathbelle" and not e:
            self.cath_until = self.now + 12
        elif n == "Abby" and not e:
            self.buff("阿比·易伤", "taken", v[1] / 100, 20)
        elif n == "Faridah" and e:
            self.buff("烙印", "taken", 0.15, 15, broken=True)
        elif n == "Shalle" and e:
            self.buff("夏儿·攻击", "atk", 0.2, 16, n)
        elif n == "Morwyn" and not e:
            r.until["switch_" + n] = 0
        elif n == "Luruka":
            if e:
                self.buff("智慧之灵", "crit", min(0.20, 0.10 + int(p.base_hp / 1600) * 0.01), 24)
            else:
                if r.spent:
                    self.buff("璐璐卡·星决", "crit", v[1] / 100, 24)
                self.hit(n, key, "冰", v[2], "勇气之灵降临", "summon")
                self.missing["勇气之灵后续攻击频率"] += 1
        elif n == "Metsa" and not e and r.spent:
            self.buff("米砂·风木", "bonus", min(0.32, 0.16 + int(p.base_hp / 1000) * 0.01), 24, elements="风木")
        elif n == "Maple":
            if e:
                if second:
                    self.buff("枫糖·二段", "bonus", 0.05, 24)
                else:
                    self.buff("枫糖·一段", "atk", 0.05, 24)
            else:
                for i in range(1, 11):
                    self.later(i, self.hit, n, key, "光", v[1], "法阵", "summon")
                self.buff("法阵·强度", "state", 0.06, 20, "front")
            if r.active("cat"):
                self.buff("枫糖·光木", "bonus", 0.06, 24, elements="光木", cap=3)
        elif n == "Mitty":
            if e:
                self.buff("米蒂·攻击", "atk", 0.10, 24, "front")
            else:
                self.buff("米蒂·雷伤", "bonus", 0.2, 24, "front", "雷")
                self.missing["米蒂多目标弹射"] += 1
        elif n == "Starborn" and e:
            self.buff("辉映", "pen", 0.1, 24)
            self.buff("星临者·易伤", "taken", 0.1, 24, elements="雷暗水冰木风光地火")
        elif n == "Anais":
            if e:
                self.buff("艾妮丝·攻击", "atk", 0.08, 24)
            elif r.spent:
                self.buff("艾妮丝·重击", "bonus", 0.15, 24, kind="hold")
        elif n == "Symphoria" and e:
            self.hit(n, key, "风", v[1])
            self.hit(n, key, "风", v[2], "露米", "summon")

    def normal(self, n, combo, chase, ghost, ammo):
        if n not in KINDS:
            self.missing[n + ".normal"] += 1
            return
        r = self.r
        v = self.values(n, "normal")
        elem, length = KINDS[n][:2]

        def deal(pct, label="普攻", element=elem, boost=0):
            self.hit(n, "normal", element, pct, label, boost=boost)

        if n == "Morwyn" and chase:
            self.hit(n, "e", "雷", self.values(n, "e")[1], "追击")
        elif n == "Faridah" and r.active("pursuit") and 1 <= combo <= 3:
            deal(v[combo], "追击")
            self.buff("法兰塔·追击", "crit_bonus", 0.08, 24, "front", cap=6)
        elif n == "Ruby" and ammo:
            self.heat(1)
            deal(v[1] / 12, "强化普攻")
        elif n == "TushanXiaoyu" and r.active("bond"):
            if r.combo == 0:
                self.fate()
                self.hit(n, "normal", "风", v[5], "强化特殊重击", "hold")
            else:
                deal(v[1] / 3, "结缘普攻")
        else:
            parts = r.third_length if n == "MinamotoChiyo" and combo == 3 else 1
            deal(v[0] / length / parts)
            if n == "Morwyn":
                deal(v[1] / length, element="风")
            if n == "MinamotoChiyo" and ghost:
                deal(v[1], "鬼手", boost=0.5 if r.marks["dark"] >= 2 else 0)
            if n == "Metsa" and combo == 4:
                self.buff("荆棘", "shred", v[1] / 100, 24)
            if n == "LanXiangzi" and combo == 4 and self.coffin_end > self.now:
                self.upgrade(min(3, self.coffin + 1))
        self.spent(n, "normal")

    def hold(self, n, duration, combo, flags):
        if n not in KINDS:
            self.missing[n + ".hold"] += 1
            return
        r = self.r
        v = self.values(n, "normal")

        def deal(pct, element=KINDS[n][0], label="重击", boost=0):
            self.hit(n, "normal", element, pct, label, "hold", boost)

        if n == "Shalle":
            if "courage" in flags:
                bonus = v[5 if "spear_window" in flags else 4] if max(r.marks["water"], r.marks["light"]) >= 2 else 0
                deal(v[3], "光", "投枪", bonus / 100)
            else:
                deal(v[1] + v[2], "光")
        elif n == "Peipei" and "enhanced" in flags:
            deal(v[2], "地", "强化重击", v[4] / 100 if max(r.marks["earth"], r.marks["light"]) >= 2 else 0)
            deal(v[3], "光", "强化重击")
            self.buff("佩佩·穿透", "pen", 0.08, 15, n, cap=3)
        elif n == "Luruka":
            deal(v[4 if duration >= 1.5 else 3 if duration >= 0.8 else 2])
            if duration >= 0.8:
                self.buff("流水之灵", "shred", v[1] / 100, 24)
        elif n == "Cathbelle":
            deal(v[4 if "cath_third" in flags or combo >= 4 else 2])
            self.buff("怪力", "state", 0.3, 12)
        elif n == "Abby":
            if "abby_entry" in flags or combo >= 3:
                for x in v[3:6]:
                    deal(x, label="重击第三型")
            else:
                deal(v[2 if combo == 2 or "abby_e" in flags else 1])
            self.buff("阿比·破架势", "state", 0.3, 24)
        elif n == "MinamotoChiyo":
            deal(v[3 if duration >= 1 else 2])
        elif n == "Metsa":
            deal(v[2])
            self.buff("荆棘", "shred", v[1] / 100, 24)
        elif n == "Mitty":
            full = duration >= 1.2
            balls = 3 if full and "charged" in flags else 1
            deal(v[4 if full else 2 if duration >= 0.7 else 1])
            if full:
                self.buff("追猎", "taken", 0.06, 24, elements="雷", cap=3, add=balls)
            if duration >= 0.7:
                ticks = 12 if full else 6
                for i in range(1, ticks + 1):
                    for _ in range(balls):
                        self.later(2 * i / ticks, self.hit, n, "normal", "雷", v[5 if full else 3], "闪电球", "summon")
        elif n == "Ruby":
            self.heat(1)
        elif n == "TushanXiaoyu":
            self.fate()
            deal(v[(4 if "special" in flags else 2) + int("bond" in flags)])
        elif n == "Symphoria":
            deal(v[3])
            self.hit(n, "normal", "风", v[5], "露米", "summon")
        elif n == "Starborn" and combo >= 4:
            deal(v[2])
            self.buff("辉映", "pen", 0.10, 24)
        elif n == "Maple":
            deal(v[1])
            if "cat" in flags:
                self.hit(n, "normal", "光", 2, "喵喵连击", "true")
        else:
            deal(v[2 if n == "Morwyn" or (n == "Anais" and combo >= 3) else 1])
        self.spent(n, "normal")

    def report(self):
        if "Symphoria" in self.panels:
            self.missing["露米自动攻击频率"] = 1
        if "Metsa" in self.panels:
            self.missing["米砂种子拾取时点"] = 1
        total = sum(h["amount"] for h in self.hits)

        def group(field):
            amounts = Counter()
            for h in self.hits:
                amounts[h[field]] += h["amount"]
            return dict(amounts)

        coverage = {}
        for key in self.latest:
            seconds = 0
            for w in self.windows:
                if w["key"] != key:
                    continue
                if w["broken_only"]:
                    seconds += sum(
                        max(0, min(b["end"], w["end"]) - max(b["start"], w["start"]))
                        for b in self.windows
                        if b["key"] == "破防"
                    )
                else:
                    seconds += w["end"] - w["start"]
            covered = [h for h in self.hits if key in h["buffs"]]
            coverage[key] = {
                "seconds": round(seconds, 6),
                "uptime": min(1, seconds / self.limit),
                "events": len(covered),
                "damage_share": sum(h["amount"] for h in covered) / total if total else None,
            }
        # 未启用可选模型时保持既有回放报告的字段和数值不变。
        panels = {n: asdict(p) for n, p in self.panels.items()}
        for panel in panels.values():
            if not panel["frame_limited_normals"]:
                del panel["frame_limited_normals"]
            if panel["stagger_multiplier"] == 1:
                del panel["stagger_multiplier"]
        target = asdict(self.target)
        if not target["element_multipliers"]:
            del target["element_multipliers"]
        return {
            "model": "single_target_estimate_v1",
            "assumptions": [
                "技能按确认时结算，重击按松开时结算，普攻按整套平均倍率",
                "单目标全中，零弦，面板默认攻击100，防御比例与抗性默认0",
                "未配置的超限和Q不计入，破防由场景驱动",
                "覆盖伤害为受该效果标记的伤害占比，不代表净提升",
            ],
            "version": current_data()["version"],
            "unity_version": current_data()["unity_version"],
            "panels": panels,
            "target": target,
            "duration": self.limit,
            "total": total,
            "dps": total / self.limit,
            "by_char": group("char"),
            "by_action": group("action"),
            "by_element": group("element"),
            "broken_damage": sum(h["amount"] for h in self.hits if h["broken"]),
            "coverage": coverage,
            "windows": self.windows,
            "hits": self.hits,
            "overloads": self.reactions,
            "excluded": dict(self.missing),
            "filtered_inputs": dict(self.dropped),
        }
