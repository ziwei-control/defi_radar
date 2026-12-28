#!/usr/bin/env python3
"""
三层雷达 · 纯 Python 版（零 AI Token 消耗）
S/A/B 三级 DeFi 协议 TVL 扫描 + 表格化推送
数据源：DeFi Llama API（韩国代理）
代替原 Hermes CronJob 版本，不再消耗 AI token

用法:
    python3 defi_three_layer.py           # 单次扫描 + 输出报告
    python3 defi_three_layer.py --push    # 扫描 + 写入 alerts
"""

import json
import sys
import time
import os
from pathlib import Path
from datetime import datetime
from dataclasses import dataclass, field
from typing import List, Dict
import subprocess
import urllib.parse

SCRIPT_DIR = Path(__file__).parent
DATA_DIR = SCRIPT_DIR / "data"
LOG_DIR = SCRIPT_DIR / "logs"
DATA_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

HISTORY_FILE = DATA_DIR / "tvl_history.json"
ALERT_FILE = LOG_DIR / "defi_alerts.txt"
LATEST_FILE = DATA_DIR / "latest_protocols.json"

# 韩国代理
PROXY_HOST = "127.0.0.1"
PROXY_PORT = "1080"

# ========== S/A/B 三级阈值 ==========
# S 级：1d TVL 涨幅 ≥ 100% 且 7d ≥ 200%
S_TIER_1D = 100.0
S_TIER_7D = 200.0

# A 级：1d ≥ 50% 或 7d ≥ 50%（满足任一，且 TVL > $1M）
A_TIER_1D = 50.0
A_TIER_7D = 50.0
A_MIN_TVL = 1_000_000  # $1M

# B 级：1d ≥ 30%（观察名单，TVL > $500K）
B_TIER_1D = 30.0
B_MIN_TVL = 500_000  # $500K

# 连续命中次数（从历史记录算）
CONSECUTIVE_S = 3   # 连续 S 级多少次重点标注


@dataclass
class Protocol:
    name: str
    symbol: str = ""
    slug: str = ""
    tvl: float = 0
    change_1d: float = 0
    change_7d: float = 0
    change_30d: float = 0
    chains: List[str] = field(default_factory=list)
    tier: str = "B"
    consecutive_hits: int = 0
    url: str = ""

    @property
    def chain_display(self):
        if not self.chains:
            return "?"
        if len(self.chains) <= 3:
            return ", ".join(self.chains).upper()
        return f"{self.chains[0].upper()}+{len(self.chains)-1}"


def http_get_json(url: str, timeout: int = 30) -> dict:
    """用 curl + SOCKS5 代理请求 JSON"""
    try:
        result = subprocess.run(
            ["curl", "-s", "--socks5-hostname", f"{PROXY_HOST}:{PROXY_PORT}",
             "--connect-timeout", "10", "-m", str(timeout), url],
            capture_output=True, text=True, timeout=timeout + 5
        )
        if result.returncode != 0:
            return None
        text = result.stdout.strip()
        if not text:
            return None
        return json.loads(text)
    except:
        return None


def fetch_protocols() -> list:
    """从 DeFi Llama 拉所有协议数据"""
    url = "https://api.llama.fi/protocols"
    data = http_get_json(url, timeout=60)
    if not data:
        print("❌ DeFi Llama 数据获取失败")
        return []
    print(f"✅ 获取 {len(data)} 个协议数据")
    # 存最新数据
    LATEST_FILE.write_text(json.dumps(data[:100], ensure_ascii=False))
    return data


def load_history() -> dict:
    if HISTORY_FILE.exists():
        try:
            return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except:
            pass
    return {"consecutive": {}, "total_hits": 0, "s_count": 0}


def save_history(h: dict):
    HISTORY_FILE.write_text(json.dumps(h, indent=2, ensure_ascii=False), encoding="utf-8")


def classify(p: Protocol, history: dict) -> str:
    """分级：S / A / B / 不入级"""
    c1d = p.change_1d or 0
    c7d = p.change_7d or 0
    tvl = p.tvl or 0

    # S 级
    if c1d >= S_TIER_1D and c7d >= S_TIER_7D:
        return "S"

    # A 级
    if tvl >= A_MIN_TVL and (c1d >= A_TIER_1D or c7d >= A_TIER_7D):
        return "A"

    # B 级
    if tvl >= B_MIN_TVL and c1d >= B_TIER_1D:
        return "B"

    return ""


def parse_protocol(item: dict) -> Protocol:
    p = Protocol(
        name=item.get("name", ""),
        symbol=item.get("symbol", ""),
        slug=item.get("slug", ""),
        tvl=float(item.get("tvl", 0) or 0),
        change_1d=float(item.get("change_1d", 0) or 0),
        change_7d=float(item.get("change_7d", 0) or 0),
        change_30d=float(item.get("change_30d", 0) or 0),
        chains=item.get("chains", []) or [],
    )
    p.url = f"https://defillama.com/protocol/{p.slug}" if p.slug else ""
    return p


def scan() -> Dict[str, List[Protocol]]:
    """全量扫描，返回分级结果"""
    print("=" * 60)
    print(f"🛰️  三层雷达扫描启动 · {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    data = fetch_protocols()
    if not data:
        return {"S": [], "A": [], "B": []}

    history = load_history()
    consecutive = history.get("consecutive", {})

    s_list = []
    a_list = []
    b_list = []

    for item in data:
        p = parse_protocol(item)
        if p.tvl <= 0:
            continue
        # 只看正涨幅的
        if p.change_1d <= 0 and p.change_7d <= 0:
            continue

        tier = classify(p, history)
        if not tier:
            # 更新连续计数（没命中就清零）
            if p.slug in consecutive:
                del consecutive[p.slug]
            continue

        p.tier = tier

        # 连续命中计数
        key = p.slug or p.name
        consecutive[key] = consecutive.get(key, 0) + 1
        p.consecutive_hits = consecutive[key]

        if tier == "S":
            s_list.append(p)
        elif tier == "A":
            a_list.append(p)
        elif tier == "B":
            b_list.append(p)

    # 按 1d 涨幅排序
    s_list.sort(key=lambda x: x.change_1d, reverse=True)
    a_list.sort(key=lambda x: x.change_1d, reverse=True)
    b_list.sort(key=lambda x: x.change_1d, reverse=True)

    history["consecutive"] = consecutive
    history["total_hits"] = history.get("total_hits", 0) + len(s_list) + len(a_list) + len(b_list)
    history["s_count"] = history.get("s_count", 0) + len(s_list)
    history["last_scan"] = datetime.now().isoformat()
    save_history(history)

    return {"S": s_list, "A": a_list, "B": b_list}


def format_number(n: float) -> str:
    """数字格式化：带单位"""
    if n >= 1e9:
        return f"${n/1e9:.2f}B"
    if n >= 1e6:
        return f"${n/1e6:.2f}M"
    if n >= 1e3:
        return f"${n/1e3:.1f}K"
    return f"${n:.0f}"


def generate_report(result: Dict[str, List[Protocol]]) -> str:
    """生成表格化报告"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M CST")
    s_list = result.get("S", [])
    a_list = result.get("A", [])
    b_list = result.get("B", [])

    history = load_history()
    total_hits = history.get("total_hits", 0)

    lines = []
    lines.append("🛰️  三层雷达系统 · " + now)
    lines.append("━" * 46)
    lines.append("")

    # S 级
    if s_list:
        lines.append(f"🔴 S 级（最高优先级）  共 {len(s_list)} 个")
        lines.append("")
        for p in s_list:
            mark = "📈" if p.consecutive_hits >= 3 else "  "
            c1d = f"📈 1d TVL +{p.change_1d:.0f}%"
            c7d = f"📈 7d TVL +{p.change_7d:.0f}%"
            hit = f"连续命中{p.consecutive_hits}次" if p.consecutive_hits > 1 else ""
            lines.append(f"🔴 {p.name if p.name else '-'}({p.symbol}) **S 级** [{p.chain_display}] {mark} {hit}")
            lines.append(f"   {c1d} · {c7d} → [链接]({p.url})")
        lines.append("")
    else:
        lines.append("🔴 S 级：当前无")
        lines.append("")

    # A 级
    if a_list:
        lines.append(f"🟢 A 级  共 {len(a_list)} 个")
        lines.append("")
        # 表格：排名 | 名称 | 链 | 1d | 7d | TVL | 连续
        lines.append("┌──┬─────────────────┬────────────┬────────┬────────┬──────────┬────┐")
        lines.append("│# │ 名称             │ 链          │  1d涨幅 │  7d涨幅 │    TVL   │ 连续│")
        lines.append("├──┼─────────────────┼────────────┼────────┼────────┼──────────┼────┤")
        for i, p in enumerate(a_list[:15], 1):
            name = (p.name[:14] + "..") if len(p.name) > 16 else p.name
            chain = p.chain_display[:10]
            c1d = f"+{p.change_1d:.0f}%" if p.change_1d >= 0 else f"{p.change_1d:.0f}%"
            c7d = f"+{p.change_7d:.0f}%" if p.change_7d >= 0 else f"{p.change_7d:.0f}%"
            tvl = format_number(p.tvl)
            cons = f"{p.consecutive_hits:>3}"
            lines.append(f"│{i:2d}│ {name:<15} │ {chain:<10} │ {c1d:>6} │ {c7d:>6} │ {tvl:>8} │ {cons}│")
        lines.append("└──┴─────────────────┴────────────┴────────┴────────┴──────────┴────┘")
        if len(a_list) > 15:
            lines.append(f"  还有 {len(a_list)-15} 个 A 级协议未展示")
        lines.append("")

    # B 级
    if b_list:
        lines.append(f"🟡 B 级（观察名单）  共 {len(b_list)} 个")
        lines.append("")
        lines.append("┌──┬─────────────────┬────────────┬────────┬──────────┐")
        lines.append("│# │ 名称             │ 链          │  1d涨幅 │    TVL   │")
        lines.append("├──┼─────────────────┼────────────┼────────┼──────────┤")
        for i, p in enumerate(b_list[:10], 1):
            name = (p.name[:14] + "..") if len(p.name) > 16 else p.name
            chain = p.chain_display[:10]
            c1d = f"+{p.change_1d:.0f}%"
            tvl = format_number(p.tvl)
            lines.append(f"│{i:2d}│ {name:<15} │ {chain:<10} │ {c1d:>6} │ {tvl:>8} │")
        lines.append("└──┴─────────────────┴────────────┴────────┴──────────┘")
        if len(b_list) > 10:
            lines.append(f"  还有 {len(b_list)-10} 个 B 级")
        lines.append("")

    # 汇总
    lines.append("─" * 46)
    lines.append(f"📊 本次命中：S 级 {len(s_list)} · A 级 {len(a_list)} · B 级 {len(b_list)}")
    lines.append(f"📈 累计历史命中：{total_hits:,}")
    lines.append("")

    return "\n".join(lines)


def main():
    result = scan()
    report = generate_report(result)
    print(report)

    # --push 参数时写入告警文件
    if "--push" in sys.argv:
        with open(ALERT_FILE, "a", encoding="utf-8") as f:
            f.write(report + "\n\n")
        print(f"✅ 报告已写入 {ALERT_FILE}")

    return result


if __name__ == "__main__":
    main()
