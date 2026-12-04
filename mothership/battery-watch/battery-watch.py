#!/usr/bin/env python3
"""母艦（MacBook）のバッテリー・電源の見張り。

launchd から5分おきに呼ばれ、次のときに通知する（同じ通知は繰り返しすぎない）。
  - AC が外れてバッテリー駆動になった／AC に戻った
  - バッテリー駆動中に残量が 30% 以下になった（15% 以下は最優先）。以後 10% 下がるごとに再通知
  - AC につないでいるのに残量が減り続けている（充電器の出力不足。9/26〜28 に 100%→6% の前例）
  - 充電器の出力が 60W 未満（1日1回）
  - スリープ無効（pmset SleepDisabled 1）が外れている（再起動で戻った前例。1日1回）

状態は ~/.config/battery-watch/ に書く:
  last.json   … 最新の測定値（state-export などで Drive の写しに載せる用）
  state.json  … 通知済みの印
  log.jsonl   … 測定と通知の記録

通知先は ~/.config/battery-watch/config.json の "notify_cmd" で決める（例は README）。
未設定なら macOS の通知センターに出すだけ。

使い方:
  battery-watch.py            測って、必要なら通知（launchd 用）
  battery-watch.py --status   測った値を表示するだけ（通知しない・状態も変えない）
  battery-watch.py --test     通知経路のテストを1通送る
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

JST = timezone(timedelta(hours=9))
HOME = Path(os.path.expanduser("~"))
DIR = HOME / ".config" / "battery-watch"
STATE = DIR / "state.json"
LAST = DIR / "last.json"
LOG = DIR / "log.jsonl"
CONFIG = DIR / "config.json"

DEFAULTS = {
    "low_pct": 30,          # バッテリー駆動中、これ以下で通知
    "critical_pct": 15,     # これ以下は最優先
    "repeat_step": 10,      # 通知後、さらにこれだけ下がったら再通知
    "min_adapter_w": 60,    # これ未満の充電器は弱い
    "ac_drain_pct": 5,      # AC 接続中に、この%以上減ったら出力不足とみなす
    "ac_drain_window_min": 60,
    "check_sleep_disabled": True,
    "notify_cmd": None,     # 例: ["/usr/bin/python3", "/Users/hiro/bin/xxx.py", "{msg}"]
}


def now() -> datetime:
    return datetime.now(JST)


def run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return ""


# ---------- 測定 ----------

def parse_batt(text: str) -> dict:
    """`pmset -g batt` を読む。

    例:
      Now drawing from 'AC Power'
       -InternalBattery-0 (id=1234)	87%; charging; 1:02 remaining present: true
    """
    out: dict = {"source": None, "pct": None, "state": None}
    m = re.search(r"Now drawing from '([^']+)'", text)
    if m:
        out["source"] = "ac" if "AC" in m.group(1) else "battery"
    m = re.search(r"(\d+)%;\s*([^;]+);", text)
    if m:
        out["pct"] = int(m.group(1))
        out["state"] = m.group(2).strip()
    return out


def parse_adapter(text: str) -> int | None:
    """`pmset -g adapter` の Wattage = 67W を読む。"""
    m = re.search(r"Wattage\s*=\s*(\d+)\s*W", text)
    return int(m.group(1)) if m else None


def parse_sleep_disabled(text: str) -> int | None:
    """`pmset -g` の SleepDisabled 1 を読む。"""
    m = re.search(r"SleepDisabled\s+(\d)", text)
    return int(m.group(1)) if m else None


def measure() -> dict:
    batt = parse_batt(run(["pmset", "-g", "batt"]))
    return {
        "ts": now().isoformat(timespec="seconds"),
        "epoch": int(time.time()),
        "host": os.uname().nodename,
        **batt,
        "adapter_w": parse_adapter(run(["pmset", "-g", "adapter"])) if batt.get("source") == "ac" else None,
        "sleep_disabled": parse_sleep_disabled(run(["pmset", "-g"])),
    }


# ---------- 判定 ----------

def decide(m: dict, st: dict, cfg: dict) -> list[tuple[str, str]]:
    """通知する (level, msg) の一覧を返し、st を更新する。level は urgent / normal。"""
    alerts: list[tuple[str, str]] = []
    pct, src = m.get("pct"), m.get("source")
    today = m["ts"][:10]
    if pct is None or src is None:
        if st.get("unreadable_day") != today:
            st["unreadable_day"] = today
            alerts.append(("normal", "母艦のバッテリー状態が読めません（pmset の出力が想定外）。"))
        return alerts

    # AC の抜き差し
    prev_src = st.get("source")
    if prev_src == "ac" and src == "battery":
        alerts.append(("urgent", f"母艦の電源が外れました。バッテリー駆動・残量 {pct}%。充電器を確認してください。"))
    elif prev_src == "battery" and src == "ac":
        alerts.append(("normal", f"母艦が電源に戻りました（残量 {pct}%）。"))
        st.pop("low_notified_at", None)
    st["source"] = src

    # バッテリー駆動中の残量低下
    if src == "battery" and pct <= cfg["low_pct"]:
        last = st.get("low_notified_at")
        if last is None or pct <= last - cfg["repeat_step"]:
            level = "urgent" if pct <= cfg["critical_pct"] else "normal"
            alerts.append((level, f"母艦のバッテリー残量 {pct}%（バッテリー駆動中）。このままだと止まります。電源につないでください。"))
            st["low_notified_at"] = pct

    # AC 接続中なのに減っている（出力不足）
    hist = [h for h in st.get("ac_hist", []) if m["epoch"] - h[0] <= cfg["ac_drain_window_min"] * 60]
    if src == "ac":
        hist.append([m["epoch"], pct])
        drop = max(h[1] for h in hist) - pct
        if drop >= cfg["ac_drain_pct"] and st.get("drain_day") != today:
            st["drain_day"] = today
            w = f"・充電器 {m['adapter_w']}W" if m.get("adapter_w") else ""
            alerts.append(("urgent", f"母艦は電源につながっているのに残量が減っています（{cfg['ac_drain_window_min']}分で -{drop}%・いま {pct}%{w}）。67W 以上の純正充電器とケーブルに替えてください。"))
    else:
        hist = []
    st["ac_hist"] = hist[-24:]

    # 弱い充電器
    w = m.get("adapter_w")
    if src == "ac" and w is not None and w < cfg["min_adapter_w"] and st.get("weak_adapter_day") != today:
        st["weak_adapter_day"] = today
        alerts.append(("normal", f"母艦の充電器が {w}W しか出ていません（{cfg['min_adapter_w']}W 以上を推奨）。"))

    # スリープ無効が外れた
    sd = m.get("sleep_disabled")
    if cfg.get("check_sleep_disabled") and sd is not None and sd != 1 and st.get("sleep_day") != today:
        st["sleep_day"] = today
        alerts.append(("normal", "母艦のスリープ無効が外れています（再起動で戻った可能性）。`sudo pmset -a disablesleep 1` で戻してください。"))

    return alerts


# ---------- 通知 ----------

def notify(level: str, msg: str, cfg: dict) -> str:
    text = ("【急ぎ】" if level == "urgent" else "") + msg
    cmd = cfg.get("notify_cmd")
    if cmd:
        argv = [a.replace("{msg}", text).replace("{level}", level) for a in cmd]
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                return "notify_cmd"
            err = (r.stderr or r.stdout).strip()[:200]
        except Exception as e:  # noqa: BLE001
            err = str(e)[:200]
        text += f"\n（通知コマンドが失敗: {err}）"
    # 最後の砦: macOS の通知センター
    safe = text.replace('"', "'")
    run(["osascript", "-e", f'display notification "{safe}" with title "母艦バッテリー" sound name "Sosumi"'])
    return "osascript"


# ---------- 本体 ----------

def load(path: Path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def save(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.replace(path)


def main(argv: list[str]) -> int:
    DIR.mkdir(parents=True, exist_ok=True)
    cfg = {**DEFAULTS, **load(CONFIG, {})}

    if "--test" in argv:
        how = notify("normal", "バッテリー見張りの通知テストです。", cfg)
        print(f"sent via {how}")
        return 0

    m = measure()
    if "--status" in argv:
        print(json.dumps(m, ensure_ascii=False, indent=1))
        return 0

    st = load(STATE, {})
    alerts = decide(m, st, cfg)
    sent = [(lvl, msg, notify(lvl, msg, cfg)) for lvl, msg in alerts]

    save(STATE, st)
    save(LAST, m)
    with LOG.open("a") as f:
        f.write(json.dumps({**m, "alerts": [[a, b] for a, b, _ in sent]}, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
