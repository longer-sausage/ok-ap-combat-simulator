"""单目标离线回放。按输入估计命中，结算假设见 docs/replay_damage.md。"""

from collections import Counter, defaultdict

from .damage import Settlement
from .game_data import KINDS, current_data, skill_frame, skills, timings


def _e_cooldown(name: str) -> float:
    # 触发后续攻击时，Symphoria 的基础冷却从 3 秒变为 18 秒。
    if name == "Symphoria":
        return 18
    return skills(name)["e"]["cd"] if name in KINDS else 24


class Resources:
    def __init__(self, spec, marks):
        self.spec = spec
        self.marks = marks
        self.last_mark = next((k for k in reversed(spec.initial_marks) if marks[k]), None)
        self.now = 0.0
        self.energy = {name: spec.initial_energy.get(name, 100.0) for name in spec.team}
        self.recharges = defaultdict(list)
        self.until = defaultdict(float)
        self.stats = Counter()
        self.fire = 0
        self.ammo = spec.initial_ammo
        self.bond = 0
        self.combo = 0
        self.spent = Counter()
        self.damage = Settlement(self)
        if spec.initial_boss_broken:
            self.damage.buff("破防", "break", 0, spec.duration)
        self.next_normal = 0.0
        self.third_inputs = 0
        self.third_length = 1
        self.stagger = 0.0
        self.dynamic_breaks = 0

    def add_stagger(self, name: str, amount: float) -> None:
        if getattr(self.spec, "dynamic_boss_break", False) and not self.damage.broken and amount > 0:
            self.stagger += amount * self.damage.panels[name].stagger_multiplier

    def advance(self, now):
        bonus = max(0, min(now, self.until["mitty"]) - self.now)
        dt = now - self.now
        real_share = getattr(self.spec, "real_energy_sharing", False)
        off_ratio = float(timings().get("share_energy_percent", 0.5)) if real_share else 1.0
        for name in self.energy:
            ratio = 1.0 if (not real_share or name == self.damage.front) else off_ratio
            self.gain(name, dt * self.spec.energy_per_second * ratio + bonus)
        self.now = now
        self.damage.advance(now)

    def gain(self, name, amount):
        self.energy[name] = min(100.0, self.energy[name] + amount)

    def gain_team(self, source: str, amount: float, *, share: float | None = None) -> None:
        """按解包 shareEnergyPercent(0.5) / petShareEnergyPercent(1.0) 为前台与后台分摊充能。"""
        if not getattr(self.spec, "real_energy_sharing", False):
            self.gain(source, amount)
            return
        ratio = float(timings().get("share_energy_percent", 0.5)) if share is None else share
        for name in self.energy:
            self.gain(name, amount if name == source else amount * ratio)

    def active(self, key):
        return self.until[key] > self.now + 1e-9

    def grant(self, elem, count=1):
        self.marks[elem] = min(self.spec.mark_cap, self.marks[elem] + count)
        self.last_mark = elem

    def spend(self, elem, count=1):
        used = min(self.marks[elem], count)
        self.marks[elem] -= used
        if used:
            self.spent[elem] += used
        return used

    def spend_one_type(self, first, second, count=1):
        # 优先消耗较多的一类，同量时优先技能描述中的第一类。
        return self.spend(max((first, second), key=lambda elem: self.marks.get(elem, 0)), count)

    def charges(self, name):
        queue = self.recharges[name]
        while queue and queue[0] <= self.now + 1e-9:
            queue.pop(0)
        return skills(name).get("e", {}).get("charges", 1) - len(queue)

    def ready(self, name, key):
        if key == "e":
            return self.charges(name) > 0 or (name == "Maple" and self.active("maple_e2"))
        if key == "r":
            return (
                name not in self.spec.r_disabled_chars
                and self.energy[name] >= skills(name).get("r", {}).get("cost", 100) - 1e-9
            )
        return True

    def switch(self, old, new):
        self.third_inputs = 0
        self.combo = 0
        self.next_normal = self.now
        self.damage.front = new
        triggered = {"exit": False, "entry": False}
        for name, key in ((old, "exit"), (new, "entry")):
            skill = skills(name).get(key)
            if not skill or self.active("switch_" + name):
                continue
            triggered[key] = True
            self.until["switch_" + name] = self.now + skill["cd"]
            self.spent.clear()
            self._trigger(old if key == "exit" else None, new if key == "entry" else None)
            self.damage.switch(name, key)
            self.add_stagger(name, 10.0)
            self.damage.sync_states()
        return triggered

    def _trigger(self, old, new):
        if new == "Symphoria":
            self.grant("wood")
        if old in ("Mitty", "Maple", "LanXiangzi"):
            self.grant({"Mitty": "lightning", "Maple": "light", "LanXiangzi": "ice"}[old])
        if old == "Starborn" and self.last_mark:
            self.grant(self.last_mark)
        if new == "MinamotoChiyo":
            self.fire = min(6, self.fire + 2)
        elif new == "Ruby" and self.spend("lightning"):
            self.ammo = 12
        elif new == "TushanXiaoyu":
            self.spend("wind")
        elif new == "Peipei":
            self.grant("earth")
        elif new == "Morwyn":
            self.until["chase"] = self.now + 2
        elif new == "Shalle":
            self.combo = 4
        elif new == "Abby":
            self.until["abby_entry"] = self.now + 2

    def cast(self, name, key):
        self.third_inputs = 0
        self.spent.clear()
        second = name == "Maple" and key == "e" and self.active("maple_e2")
        if name == "Cathbelle" and key in ("e", "r"):
            self.until["cath_third"] = self.now + 2 if key == "r" else 0
        self._cast(name, key)
        self.damage.cast(name, key, second)
        self.damage.sync_states()

    def _cast(self, name, key):
        if key == "q":
            if getattr(self.spec, "real_energy_sharing", False):
                self.gain_team(name, 8.0, share=float(timings().get("pet_share_energy_percent", 1.0)))
            self.add_stagger(name, 8.0)
            return
        e = key == "e"
        if e:
            if name == "Maple" and self.active("maple_e2"):
                self.until["maple_e2"] = 0
                self.stats["maple_e2"] += 1
            else:
                queue = self.recharges[name]
                cd = self.spec.skill_cooldowns.get("e", _e_cooldown(name))
                queue.append((queue[-1] if queue else self.now) + cd)
                if name == "Maple" and self.active("cat"):
                    self.until["maple_e2"] = self.now + 10
            if getattr(self.spec, "real_energy_sharing", False):
                self.gain_team(name, max(6.0, self.spec.energy_per_hit))
            else:
                self.gain(name, self.spec.energy_per_hit)
            self.add_stagger(name, 14.0)
        else:
            self.energy[name] = 0
            self.add_stagger(name, 22.0)

        if name == "MinamotoChiyo":
            self.fire = min(6, self.fire + (3 if e else 4))
            self.grant("dark", 1 if e else 2)
            self.combo = 0
        elif name == "Cathbelle":
            if e:
                self.grant("lightning")
                self.grant("dark")
            else:
                self.spend_one_type("lightning", "dark", 2)
        elif name == "LanXiangzi":
            self.grant("ice" if e else "dark", 1 if e else 2)
            if not e:
                self.until["lan_buff"] = self.now + 24
        elif name == "Morwyn":
            if e:
                self.until["chase"] = self.now + 2
            else:
                self.spend("lightning", 2)
                self.spend("wind", 2)
                self.charges(name)
                # 刷新正在回复的一层，后续充能重新从当前时刻计。
                queue = self.recharges[name]
                if queue:
                    queue.pop(0)
                    if queue:
                        queue[0] = self.now + self.spec.skill_cooldowns.get("e", _e_cooldown(name))
        elif name == "Mitty":
            self.grant("lightning", 1 if e else 3)
            self.until["charged"] = self.now + 24
            if e:
                self.until["mitty"] = self.now + 10
        elif name == "Starborn" and self.last_mark:
            self.grant(self.last_mark)
        elif name == "Luruka" and not e:
            self.stats["luruka_r_with_mark"] += self.spend_one_type("water", "ice")
            self.grant("ice")
        elif name == "Abby":
            if e:
                self.grant("water", 2)
                self.gain(name, 5)
                self.until["abby_entry"] = 0
                self.until["abby_e"] = self.now + 2
            else:
                self.spend_one_type("water", "wood", 2)
        elif name == "Shalle":
            if self.active("courage"):
                self.stats["courage_overlap"] += 1
            self.until["courage"] = self.until["spear_window"] = self.now + 8
            if not e:
                self.grant("light")
        elif name == "Peipei":
            self.grant("earth")
            self.until["enhanced"] = self.now + 15
        elif name == "Ruby":
            used = self.spend("fire")
            if not e:
                used += self.spend("lightning")
                self.until["infinite"] = self.now + 5 * used
                self.stats[f"ruby_r_{used}_marks"] += 1
            if used:
                self.ammo = 12
        elif name == "Faridah":
            if e:
                self.grant("wind", 2)
                self.until["pursuit"] = self.now + 2
                self.combo = 0
            else:
                self.spend_one_type("wind", "lightning", 2)
        elif name == "Maple":
            self.grant("light", 1 if e else 2)
            if not e:
                self.grant("wood")
                self.until["cat"] = self.now + 10
        elif name == "Metsa":
            self.grant("wind")
            if not e:
                self.grant("wood")
                self.spend("wood")
        elif name == "TushanXiaoyu":
            if e:
                self.spend("light")
                self.until["special"] = self.now + 2
            else:
                self.spend("wind", 3)
                self.spend("light", 3)
                self.start_bond()
                self.until["special"] = self.now + 2
        elif name == "Anais":
            if e:
                self.grant("light")
            else:
                self.spend_one_type("light", "earth")
        elif name == "Symphoria":
            self.spend("wood", 1 if e else 2)
            if not e:
                self.spend("wind", 2)

    def start_bond(self):
        self.until["bond"] = self.now + 10
        self.bond = 0
        self.grant("wind", 2)
        self.combo = 0

    def shoot(self):
        if not self.active("infinite"):
            self.ammo = max(0, self.ammo - 1)
        self.attack_energy("Ruby")

    def attack_energy(self, name):
        # 连点频率不能直接当作有效命中率。按每人每 0.3 秒最多一笔估算。
        key = f"hit_{name}"
        if not self.active(key):
            self.gain_team(name, self.spec.energy_per_hit)
            self.until[key] = self.now + 0.3
        self.add_stagger(name, 2.5)

    def normal(self, name):
        if self.now + 1e-9 < self.next_normal:
            self.damage.dropped[name] += 1
            return
        panel = self.damage.panels[name]
        interval = panel.interval
        if panel.frame_limited_normals and (steps := skill_frame(name, "normal").get("step_secs")):
            # 只限制下一次可计入的命中，不替调度器等待。过早的输入仍消耗时间。
            interval = max(interval, steps[self.combo % len(steps)])
        self.next_normal = self.now + interval
        self.spent.clear()
        ghost = self.stats["ghost"]
        chase = self.active("chase")
        ammo = self.ammo or self.active("infinite")
        combo = self.combo + 1
        if name == "MinamotoChiyo" and combo == 3 and not self.third_inputs:
            # 第三段可以连续协同四次，按当前业火均分第三段本体倍率。
            self.third_length = min(4, max(1, self.fire))
        self._normal(name)
        self.damage.normal(name, combo, chase, self.stats["ghost"] > ghost, ammo)
        if name == "MinamotoChiyo" and combo == 3:
            self.third_inputs += 1
            if self.third_inputs < self.third_length:
                self.combo = 2
            else:
                self.third_inputs = 0
        self.damage.sync_states()
        if name in KINDS and name not in ("TushanXiaoyu", "Morwyn", "Shalle") and self.combo >= KINDS[name][1]:
            self.combo = 0

    def _normal(self, name):
        if name == "Ruby":
            self.shoot()
            return
        self.attack_energy(name)
        self.combo += 1
        if name == "MinamotoChiyo":
            if self.combo >= 3 and self.fire:
                self.fire -= 1
                self.stats["ghost"] += 1
                if self.marks["dark"] >= 2:
                    self.stats["ghost_buffed"] += 1
        elif name == "Morwyn":
            if self.active("chase"):
                self.until["chase"] = 0
                self.until["bright"] = self.now + 8
                self.spend("lightning")
                self.combo = 3
            elif self.combo == 4 and self.active("bright"):
                self.spend("lightning")
            elif self.combo == 5:
                self.grant("lightning")
                self.combo = 0
        elif name == "Shalle" and self.combo >= 6:
            self.grant("water")
            self.until["courage"] = self.now + 8
            self.combo = 0
        elif name == "Faridah" and self.active("pursuit") and self.combo in (2, 3):
            self.spend_one_type("wind", "lightning")
        elif name == "TushanXiaoyu":
            if self.active("bond") and (self.active("special") or self.combo >= 4):
                self.spend("wind")
                self.combo = 0
                self.until["special"] = 0
            elif not self.active("bond") and self.combo >= 5:
                self.grant("wind")
                self.until["special"] = self.now + 1
                self.combo = 0

    def hold(self, name, duration):
        self.third_inputs = 0
        if duration < current_data()["long_press"]:
            self.damage.missing["未达长按阈值"] += 1
            return
        self.spent.clear()
        combo = self.combo
        flags = {k for k in self.until if self.active(k)}
        self._hold(name, duration)
        self.damage.hold(name, duration, combo, flags)
        if name == "Cathbelle":
            self.until["cath_third"] = 0
        self.damage.sync_states()

    def _hold(self, name, duration):
        self.gain_team(name, self.spec.energy_per_hit)
        self.add_stagger(name, 8.0)
        if name == "MinamotoChiyo":
            self.fire = min(6, self.fire + 3)
        elif name == "Ruby":
            self.ammo = min(12, self.ammo + 1)
            if not self.active("ruby_mark"):
                self.grant("fire")
                self.until["ruby_mark"] = self.now + 10
        elif name == "TushanXiaoyu" and self.active("bond") and self.active("special"):
            self.spend("wind")
            self.until["special"] = 0
        elif name == "TushanXiaoyu" and not self.active("bond"):
            if self.active("special"):
                self.bond += 40
                self.spend("wind")
                self.until["special"] = 0
            else:
                self.bond += 5 * max(1, int(duration / 0.2))
            if self.bond >= 100:
                self.start_bond()
        elif name == "Luruka" and duration >= 0.8:
            self.grant("water")
            self.until["shred"] = self.now + 24
        elif name == "Maple":
            self.until["cat"] = self.now + 10
        elif name == "Mitty" and duration >= 1.2 and self.active("charged"):
            self.grant("lightning")
            self.until["charged"] = 0
        elif name == "Cathbelle":
            self.spend_one_type("lightning", "dark", 2 if self.active("cath_third") or self.combo >= 4 else 1)
            if self.recharges[name]:
                self.recharges[name][0] -= 3
        elif name == "Abby" and (self.active("abby_entry") or self.combo >= 3):
            self.spend_one_type("water", "wood", 2)
            self.until["abby_entry"] = 0
        elif name == "Abby" and (self.active("abby_e") or self.combo == 2):
            self.gain(name, 3)
            self.until["abby_e"] = 0
        elif name == "Peipei":
            self.stats["enhanced_heavy" if self.active("enhanced") else "plain_heavy"] += 1
        elif name == "Shalle":
            if self.active("courage"):
                boosted = self.active("spear_window") and max(self.marks["water"], self.marks["light"]) >= 2
                self.stats["boosted_spear" if boosted else "spear"] += 1
                self.until["courage"] = 0
                self.combo = 4
                return
            self.stats["plain_thrust"] += 1
        self.combo = 0
