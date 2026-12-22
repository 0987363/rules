"""按解析地域合并源规则，GeoSite 选择器交给 OxiDNS 在运行时加载。"""

import json
import re

import loon


OLD_CONFIGS = {"geosite.yaml", "sequence.yaml"}
# 顺序只决定 DNS 解析方向。未命中时直接使用海外标记。
STAGES = {
    1: ("cn", "国内入口优先"),
    2: ("global", "海外解析例外"),
    3: ("cn", "国内通用"),
}
MARKS = {"cn": 10001, "global": 10002}


def aggregate(groups):
    """以 routing 中的 geosite:cn 为界，后面的全球规则由海外默认出口承接。"""
    boundary = min((level for (level, _), rows in groups.items() if "geosite:cn" in rows), default=None)
    domestic, overseas = set(), set()
    for (level, region), rows in groups.items():
        if region == "cn":
            domestic.update(rows)
        elif boundary is not None and level < boundary:
            overseas.update(rows)
    domestic.discard("geosite:cn")
    if any(r.endswith(".qsstor.com") and r.startswith("domain:") for r in domestic):
        domestic.add("domain:qsstor.com")
    # 完全相同的规则优先按国内解析。主机精确匹配与父域覆盖仍分别判断。
    return {1: sorted(domestic), 2: sorted(overseas - domestic), 3: ["geosite:cn"] if boundary else []}


def covered(host, domains):
    labels = host.split(".")
    return any(".".join(labels[i:]) in domains for i in range(len(labels)))


def suffixes(pattern):
    """只提取由结尾锚点保证的字面后缀。不能证明每个分支都被覆盖时保留原正则。"""
    if not pattern.endswith("$") or "(?" in pattern or r"\\" in pattern:
        return []
    body = pattern[:-1]
    # 有限地域分支可直接比较完整的后缀，避免把大陆和海外 OSS 都归为 aliyuncs.com。
    if body.startswith(loon.SUFFIX):
        hosts = loon.expand(body[len(loon.SUFFIX):])
        if hosts and all(re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*", h) for h in hosts):
            return hosts
    outer = body
    while "(" in outer:
        reduced = re.sub(r"\([^()]*\)", "", outer)
        if reduced == outer:
            return []
        outer = reduced
    if "|" in outer:
        return []
    # 从完整标签边界开始，只展开后缀中的有限分支，例如 amazonaws\.(com|eu)。
    for match in re.finditer(r"\\\.", body):
        tail = body[match.end():]
        if re.fullmatch(r"(?:[a-z0-9-]|\\\.|[()|?])+", tail):
            hosts = loon.expand(tail)
            if hosts and all(re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*", h) for h in hosts):
                return hosts
    return []


class Coverage:
    """为单个优先级记录可证明的覆盖范围。"""

    def __init__(self, entries):
        self.entries = set(entries)
        self.domains = {r[7:] for r in self.entries if r.startswith("domain:")}
        self.names = self.domains | {r[5:] for r in self.entries if r.startswith("full:")}
        self.patterns = [re.compile(r[7:]) for r in self.entries if r.startswith("regexp:")]
        # 反向正则可能只命中某个子域，直接用父域去匹配正则会漏掉它。
        self.names.update(h for pattern in self.patterns for h in suffixes(pattern.pattern))
        # 还要识别反向的父域覆盖，例如 sc.com 覆盖 cn.sc.com。
        self.parents = set()
        for name in self.names:
            while "." in name:
                name = name.partition(".")[2]
                self.parents.add(name)
        self.keywords = [r[8:] for r in self.entries if r.startswith("keyword:")]

    def includes(self, rule):
        if rule in self.entries:
            return True
        kind, value = rule.split(":", 1)
        if kind in ("domain", "full"):
            return covered(value, self.domains)
        tails = suffixes(value) if kind == "regexp" else []
        return bool(tails) and all(covered(h, self.domains) for h in tails)

    def intersects(self, rule):
        kind, value = rule.split(":", 1)
        tails = suffixes(value) if kind == "regexp" else [value]
        if not tails or kind == "keyword" or self.keywords:
            return True
        for host in tails:
            if host in self.names or covered(host, self.domains):
                return True
            if any(p.search(host) for p in self.patterns):
                return True
            if kind != "full" and host in self.parents:
                return True
        return False


def compact(groups, sites):
    """从国内通用组与海外业务规则的交集选出第二级，保留 GeoSite 整组。"""
    def expand(rows):
        return (entry for rule in rows for entry in sites.get(rule, [rule]))

    cn = Coverage(expand(groups[3]))
    priority = Coverage(expand(groups[1]))
    # 第一级已匹配的域名不会到达第二级。只与剩下的国内范围比较。
    remaining = Coverage(r for r in cn.entries if not priority.includes(r))
    overseas = set()
    for rule in groups[2]:
        if rule == "geosite:google" or any(
            not priority.includes(entry) and remaining.intersects(entry)
            for entry in sites.get(rule, [rule])
        ):
            overseas.add(rule)

    if "geosite:google" in overseas:
        google = Coverage(sites["geosite:google"])
        for child in overseas & {"geosite:google-play", "geosite:youtube"}:
            if all(google.includes(r) for r in sites[child]):
                overseas.remove(child)

    exceptions = Coverage(expand(overseas))
    for n, rows in ((1, groups[1]), (2, overseas), (3, groups[3])):
        selectors = sorted(r for r in rows if r.startswith("geosite:"))
        members = Coverage(expand(selectors))
        domains = {r[7:] for r in rows if r.startswith("domain:")}
        extras = []
        for r in sorted(rows):
            if r.startswith("geosite:") or members.includes(r):
                continue
            if r.startswith("domain:") and covered(r[7:].partition(".")[2], domains):
                continue
            # 国内入口只有在第三段已覆盖、且不会被中间的海外例外截走时才可省略。
            if n == 1 and cn.includes(r) and not exceptions.intersects(r):
                continue
            extras.append(r)
        if selectors or extras:
            yield n, selectors, extras


def render(groups, sites):
    lines = ["# 在主配置中 include 本文件，通过 jump rules_dns 调用。未命中时默认海外解析。", "plugins:"]
    sequence = []
    for n, selectors, extras in compact(groups, sites):
        region, title = STAGES[n]
        tag = f"rules_{n:02d}_{region}"
        lines.append(f"  # {n:02d} {title}")
        if selectors:
            site = tag + "_site" if extras else tag
            lines.extend([f"  - tag: {site}", "    type: geosite", "    args:",
                          '      file: "/etc/oxidns/data/geosite.dat"', "      selectors:"])
            lines.extend(f'        - "{s[8:]}"' for s in selectors)
        if extras:
            lines.extend([f"  - tag: {tag}", "    type: domain_set", "    args:"])
            if selectors:
                lines.append(f'      sets: ["{site}"]')
            lines.append("      exps:")
            lines.extend("        - " + json.dumps(r, ensure_ascii=False) for r in extras)
        sequence.extend(['      - matches: "qname $' + tag + '"', f'        exec: "goto rules_{region}"'])
        lines.append("")
        print(f"OxiDNS {n:02d} {title}  GeoSite {len(selectors)}  补充规则 {len(extras)}")
    for region, mark in MARKS.items():
        lines.extend([f"  - tag: rules_{region}", "    type: sequence", "    args:",
                      f'      - exec: "mark {mark}"', '      - exec: "return"', ""])
    lines.extend(["  - tag: rules_dns", "    type: sequence", "    args:", *sequence,
                  '      - exec: "goto rules_global"'])
    return {"oxidns/rules.yaml": lines}
