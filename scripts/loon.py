"""仅生成能保留域名匹配范围的 Loon 订阅规则。"""

import re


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


def convert(rules, translations=None):
    result, skipped = [], []
    for rule in rules:
        if translations and rule in translations:
            entries = translations[rule]["loon"]
            if entries:
                result.extend(entries)
            else:
                skipped.append(rule)
            continue
        kind, value = rule.split(":", 1)
        if kind != "regexp":
            result.append(f"{TYPES[kind]},{value}")
        elif converted := regex_rules(value):
            result.extend(converted)
        else:
            skipped.append(rule)
    return list(dict.fromkeys(result)), skipped
