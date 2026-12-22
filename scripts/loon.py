"""转换 Loon 域名规则，单列近似匹配及只覆盖已知端点的正则。"""

from dataclasses import dataclass
import json
from pathlib import Path
import re

import loon_logic


CATALOG = Path("data/cloud-endpoints.json")
TYPES = {"domain": "DOMAIN-SUFFIX", "full": "DOMAIN", "keyword": "DOMAIN-KEYWORD"}
SUFFIX = r"(^|\.)"
# 只识别含义确定的正则子集。尤其不能把 [^.]+ 或 \d+ 替换为可跨点的 *。
TOKEN = re.compile(
    r"\\\.|[a-z0-9_-]|\[(?:[a-z0-9](?:-[a-z0-9])?)+\]|\.\+|\.\*|\.|\(\?:|[()|]"
)
GLOB = {r"\.": ".", ".": "?", ".+": "?*", ".*": "*"}
MAX_VARIANTS = 4096


def expand(body):
    """展开分组、分支和可选项，遇到不支持的结构时放弃整条正则。"""
    stack = []
    alternatives, current = [], [""]
    pos = 0
    while pos < len(body):
        match = TOKEN.match(body, pos)
        if not match:
            return []
        token, pos = match.group(), match.end()
        if token in ("(", "(?:"):
            stack.append((alternatives, current))
            alternatives, current = [], [""]
            continue
        if token == "|":
            if not stack:  # 顶层分支可能使首尾锚点只约束部分表达式
                return []
            alternatives.extend(current)
            current = [""]
            continue
        if token == ")":
            if not stack:
                return []
            values = alternatives + current
            alternatives, current = stack.pop()
        else:
            values = [GLOB.get(token, token)]
        if body.startswith("?", pos):
            if token not in (".+", ".*"):  # .+? 和 .*? 的问号只改变贪婪性
                values.append("")
            pos += 1
        if len(current) * len(values) + len(alternatives) > MAX_VARIANTS:
            return []
        current = [prefix + value for prefix in current for value in values]
    return [] if stack or "" in current else current


def regex_rules(pattern):
    suffix = pattern.startswith(SUFFIX)
    if not pattern.endswith("$"):
        return []
    if suffix:
        body = pattern[len(SUFFIX):-1]
    elif pattern.startswith("^"):
        body = pattern[1:-1]
    elif pattern.startswith((".+", ".*")):
        # 前导任意字符已允许从主机名起点开始匹配。
        body = pattern[:-1]
    else:
        return []

    rules = []
    for host in expand(body):
        if any(char in host for char in "[*?"):
            rules.append(f"DOMAIN-WILDCARD,{host}")
            if suffix:
                rules.append(f"DOMAIN-WILDCARD,*.{host}")
        elif suffix:
            rules.append(f"DOMAIN-SUFFIX,{host}")
        else:
            rules.append(f"DOMAIN,{host}")
    return rules


def load_catalog(data=None):
    if data is None:
        data = (Path(__file__).resolve().parents[1] / CATALOG).read_bytes()
    catalog = json.loads(data)
    if set(catalog) != {"aws", "oracle", "google", "alibaba", "huawei"}:
        raise ValueError("云端点快照缺少厂商或包含未知厂商")
    hosts = {}
    for provider, values in catalog.items():
        for origin in ("listed", "derived"):
            if not values[origin]:
                raise ValueError(f"云端点快照为空 {provider}/{origin}")
            for host in values[origin]:
                if host in hosts or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host):
                    raise ValueError(f"云端点重复或格式无效 {host}")
                hosts[host] = origin
    return hosts


@dataclass
class Projection:
    # directive 仅用于 Codex 与本地校验器之间的约定，不写入订阅。
    entries: list
    directive: str = ""
    parent: str = ""
    listed: int = 0
    derived: int = 0


def project(pattern, catalog):
    direct = regex_rules(pattern)
    if direct:
        return Projection(direct)

    if pattern == r"^[a-z0-9]+-apidata\.googleusercontent\.com$":
        return Projection([loon_logic.apidata()], "@and")
    if pattern in loon_logic.WILDCARDS:
        return Projection(["DOMAIN-WILDCARD," + h for h in loon_logic.WILDCARDS[pattern]], "@glob")
    if pattern in loon_logic.COMBINATIONS:
        suffixes, keys = loon_logic.COMBINATIONS[pattern]
        return Projection([loon_logic.scoped(s, keys) for s in suffixes], "@scoped")
    if pattern in loon_logic.S3_BRANCHES:
        return Projection(loon_logic.merged_s3({pattern}), "@s3")
    for host in ("googlevideo.com", "xn--ngstr-lra8j.com"):
        if pattern == r"^r+[0-9]+(---|\.)sn-(2x3|ni5|j5o)\w{5}\." + host.replace(".", r"\.") + "$":
            return Projection([], "@covered", parent=host)

    # 仅当锚点保证整个前缀均可匹配时才允许后缀。禁止把区域名泛化为 *。
    if not pattern.endswith("$"):
        return Projection([])
    for anchor, prefix, directive in (
        (SUFFIX, "DOMAIN-SUFFIX,", "@suffix"),
        (r".+\.", "DOMAIN-WILDCARD,*.", "@subdomain"),
        ("^", "DOMAIN,", "@exact"),
    ):
        if not pattern.startswith(anchor):
            continue
        body = pattern[len(anchor):-1]
        if "(?" in body or "^" in body.replace("[^", "[") or "$" in body:
            return Projection([])
        matcher = re.compile(body)
        matches = sorted(host for host in catalog if matcher.fullmatch(host))
        if not matches:
            return Projection([])
        listed = sum(catalog[h] == "listed" for h in matches)
        if anchor != "^":
            combined = loon_logic.compact(body, matches, anchor != SUFFIX)
            if combined:
                return Projection(combined, "@and", listed=listed, derived=len(matches) - listed)
        return Projection([prefix + h for h in matches], directive,
                          listed=listed, derived=len(matches) - listed)
    return Projection([])


def convert(rules, translations=None, *, catalog=None):
    result, skipped = [], []
    limited = 0
    domains = {r[7:] for r in rules if r.startswith("domain:")}
    s3 = loon_logic.merged_s3({r[7:] for r in rules if r.startswith("regexp:")})
    for rule in rules:
        kind, value = rule.split(":", 1)
        translated = translations.get(rule) if translations else None
        if kind != "regexp":
            result.extend(translated if translated is not None else [f"{TYPES[kind]},{value}"])
            continue
        if catalog is None:
            catalog = load_catalog()
        plan = project(value, catalog)
        if plan.parent in domains:
            continue
        if not plan.entries:
            skipped.append(rule)
            continue
        if plan.directive in ("@glob", "@scoped", "@s3") or plan.listed or plan.derived:
            limited += 1
        if plan.directive == "@s3":
            result.extend(s3)
            s3 = []
        elif translated is not None and plan.directive in ("", "@glob", "@scoped"):
            result.extend(translated)
        else:
            result.extend(plan.entries)
    return list(dict.fromkeys(result)), skipped, limited
