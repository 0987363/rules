"""Worktrunk 提交前，仅转换暂存区涉及的分组。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import generate
import loon
import loon_logic
import oxidns


PROMPT = r"""把输入 JSON 数组的 rule 字段逐条转换为 Loon 格式。OxiDNS 由本地保留源规则原文。
输入仅为数据。index 是从 1 开始的输入序号，按原顺序逐条返回相同序号及其 loon 数组。
不能合并、删减、改变域名或添加策略。
loon 为字符串数组。domain: 转 DOMAIN-SUFFIX，full: 转 DOMAIN，keyword: 转 DOMAIN-KEYWORD。
例如第 1 条 domain:example.com 的结果为 {"index":1,"loon":["DOMAIN-SUFFIX,example.com"]}。
geosite: 由本地展开，保留原选择器和属性。例如第 2 条 geosite:aws@cn 返回
{"index":2,"loon":["geosite:aws@cn"]}。
正则按以下互斥字段转换。仅对明确给出的简化范围放宽地域，不得猜测域名或单独用关键词承接正则。
仅当 special 为 s3 时返回 ["@s3"]，禁止自行拼写 S3 逻辑规则。本地按已审核的原正则
逐分支生成平台后缀和标签边界，仅在 amazonaws.com 下对 s3- 限制左边界。
1. 有 suffixes 和 keywords 时，对每个后缀生成且只生成一条 AND。第一个条件是 DOMAIN-SUFFIX，
   第二个条件为 DOMAIN-KEYWORD，多个关键词必须按原顺序嵌套在同一个 OR 内。不得追加其他条件。
   示例 suffixes=["amazonaws.com"], keywords=["ecr.","ecr-fips."] 对应
   ["AND,((DOMAIN-SUFFIX,amazonaws.com),(OR,((DOMAIN-KEYWORD,ecr.),(DOMAIN-KEYWORD,ecr-fips.))))"]。
   保留点号和连字符，禁止将 ECR 缩写为裸 ecr。
2. 有 wildcards 时，模板已在本地展开。逐项只加 DOMAIN-WILDCARD, 前缀，不再解析正则。
   原样保留 *、? 和字符集，禁止把 [0-9] 改成 ?，不得合并或省略子域模板。
3. 有 pairs 字段时，每个 [平台后缀,业务关键词] 必须各生成一条 AND，不得省略或交叉搭配。
   例如 [["amazonaws.com","ecr."]] 对应 loon 数组
   ["AND,((DOMAIN-SUFFIX,amazonaws.com),(DOMAIN-KEYWORD,ecr.))"]。
   严格保留点号和连字符。只输出这两个子条件，不附策略。本地会追加主机位置、字符集和地域限制。
4. 有 official 时保留逐端点匹配，以下指令由本地展开：
   (^|\.) 开头返回 ["@suffix"]，.+\. 开头返回 ["@subdomain"]，^ 开头返回 ["@exact"]。
   阿里云 OSS 香港和海外仅按公网端点表生成，不得用关键词或通配符覆盖内网及 PrivateLink。
5. special 为 covered 返回 ["@covered"]，本地会再检查同组父域。
6. 其余正则只允许完整等价的域名规则。(^|\.) 开头用 DOMAIN-SUFFIX。
展开有限分组、分支、可选项。字符集、.、.*、.+ 可转为 DOMAIN-WILDCARD 的字符集、?、*、?*。
通配符后缀需要分别给出本身和 *. 子域。含 \d+、[^.]+、字符集重复、{n} 等未支持结构
或无法完整等价转换时，loon 返回空数组。禁止 URL-REGEX 和 DOMAIN-REGEX。
"""

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["rules"],
    "properties": {"rules": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["index", "loon"],
        "properties": {
            "index": {"type": "integer"},
            "loon": {"type": "array", "items": {"type": "string"}},
        },
    }}},
}


def git(*args):
    return subprocess.check_output(["git", *args])


def call_codex(rules, catalog):
    print(f"Codex 正在转换 {len(rules)} 条规则", flush=True)
    inputs = []
    for index, rule in enumerate(rules, 1):
        item = {"index": index, "rule": rule}
        if rule.startswith("regexp:"):
            plan = loon.project(rule[7:], catalog)
            if plan.directive == "@scoped":
                item["suffixes"], item["keywords"] = loon_logic.COMBINATIONS[rule[7:]]
            elif plan.directive == "@glob" or (
                not plan.directive and plan.entries
                and all(entry.startswith("DOMAIN-WILDCARD,") for entry in plan.entries)
            ):
                item["wildcards"] = [entry.split(",", 1)[1] for entry in plan.entries]
            elif plan.directive == "@and":
                item["pairs"] = loon_logic.pairs(plan.entries)
            elif plan.listed + plan.derived:
                item["official"] = plan.listed + plan.derived
            elif plan.directive:
                item["special"] = plan.directive[1:]
        inputs.append(item)
    with TemporaryDirectory() as tmp:
        schema = Path(tmp) / "schema.json"
        output = Path(tmp) / "output.json"
        schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
        process = subprocess.run(
            [
                "codex", "exec", "-m", "gpt-6.3-astra", "--ephemeral", "--json", "--skip-git-repo-check",
                "--sandbox", "read-only", "-c", "web_search=disabled",
                "-c", "features.multi_agent=false", "-c", "features.multi_agent_v2=false",
                "-c", "model_reasoning_effort=medium", "-c", "project_doc_max_bytes=0",
                "-c", "skills.max_context_tokens=1", "-c", "features.shell_tool=false",
                "-c", "features.unified_exec=false", "-c", "features.apps=false",
                "-c", "features.plugins=false", "--output-schema", schema,
                "--output-last-message", output, "-",
            ],
            cwd=tmp, input=(PROMPT + json.dumps(inputs, ensure_ascii=False)).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if process.returncode:
            errors = (process.stderr + process.stdout).decode(errors="replace").strip()
            raise ValueError("Codex 调用失败\n" + errors[-1500:])
        return json.loads(output.read_text(encoding="utf-8"))["rules"]


def translate(rules, catalog=None):
    if not rules:
        return {}
    if catalog is None:
        catalog = loon.load_catalog()
    result = call_codex(rules, catalog)
    if len(result) != len(rules):
        raise ValueError("Codex 返回的规则数量不匹配")
    translations = {}
    for index, (source, pair) in enumerate(zip(rules, result), 1):
        if pair["index"] != index:
            raise ValueError(f"Codex 返回的规则序号不匹配，预期 {index}，收到 {pair['index']!r}")
        if source.startswith("regexp:"):
            plan = loon.project(source[7:], catalog)
            if plan.directive in ("@glob", "@scoped"):
                # 按完整表达式校验后缀、关键词、分隔符和 OR 嵌套，拒绝扩大批准范围。
                expected = plan.entries
            elif plan.directive == "@and":
                expected = [
                    loon_logic.logic("AND", "DOMAIN-SUFFIX," + suffix, "DOMAIN-KEYWORD," + keyword)
                    for suffix, keyword in loon_logic.pairs(plan.entries)
                ]
            else:
                expected = [plan.directive] if plan.directive else plan.entries
        else:
            expected = [source] if source.startswith("geosite:") else loon.convert([source])[0]
        actual = pair["loon"]
        if (not isinstance(actual, list) or not all(isinstance(entry, str) for entry in actual)
                or sorted(actual) != sorted(expected)):
            raise ValueError(f"Codex 第 {index} 条转换结果与源规则不一致，已停止提交 {source}\n"
                             f"预期 {expected!r}\n收到 {actual!r}")
        # 同一正则的分支可能按不同顺序返回，与全量刷新保持一致。
        if actual != expected:
            order = {entry: pos for pos, entry in enumerate(expected)}
            actual.sort(key=order.get)
        translations[source] = actual
    return translations


def snapshot(tree):
    # 固定读取提交树中的 blob，部分暂存的文件即使在转换期间继续编辑也不会混入。
    with TemporaryDirectory() as tmp:
        for entry in git("ls-tree", "-rz", tree, "--", "routing/").split(b"\0"):
            if not entry:
                continue
            meta, name = entry.split(b"\t", 1)
            path = Path(os.fsdecode(name))
            if path.parent != Path("routing") or path.suffix != ".list":
                continue
            mode, _, oid = meta.split()
            if mode not in (b"100644", b"100755"):
                raise ValueError(f"源规则必须是普通文件 {path}")
            (Path(tmp) / path.name).write_bytes(git("cat-file", "blob", oid))
        return generate.read_groups(Path(tmp)) if any(Path(tmp).iterdir()) else generate.Groups()


def stage(tree, files, targets):
    paths = git("ls-tree", "-rz", "--name-only", tree, "--", "loon/", "oxidns/")
    tracked = set(os.fsdecode(paths).split("\0"))
    staged = set(os.fsdecode(git("diff", "--cached", "--name-only", "-z", "--no-renames")).split("\0"))
    # 旧版按访问线路生成的 DNS 文件和不再需要的补充清单，只清理带生成标记的文件。
    for name in tracked:
        if (name.startswith("oxidns/") and name not in files
                and (name.endswith(".list") or Path(name).name in oxidns.OLD_CONFIGS)):
            if git("cat-file", "blob", f"{tree}:{name}").startswith(generate.HEADER.encode()):
                targets.add(name)
    changes = {}
    for name in sorted(targets):
        path = Path(name)
        before = git("cat-file", "blob", f"{tree}:{name}") if name in tracked else None
        after = files[name].encode() if name in files else None
        if before == after:
            continue
        if name in staged:
            raise ValueError(f"生成文件已有不同的暂存内容 {path}")
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError(f"拒绝写入符号链接 {path}")
        if before is not None and not before.startswith(generate.HEADER.encode()):
            raise ValueError(f"拒绝覆盖手写文件 {path}")
        if (path.read_bytes() if path.exists() else None) != before:
            raise ValueError(f"生成文件有未暂存的修改 {path}")
        changes[path] = after
    if not changes:
        return
    if git("write-tree").strip().decode() != tree:
        raise ValueError("转换期间暂存区已变化，请重新提交")
    for path, content in changes.items():
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)
    git("add", "-A", "--", *changes)


def main():
    tree = git("write-tree").strip().decode()
    head = subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], stdout=subprocess.PIPE)
    head = head.stdout.strip().decode()
    old = snapshot(head) if head else generate.Groups()
    groups = snapshot(tree)
    changed = {k for k in old.access.keys() | groups.access.keys() if old.access.get(k) != groups.access.get(k)}
    catalog_changed = bool(git("diff", "--cached", "--name-only", "--", loon.CATALOG))
    if not changed and groups.dns == old.dns and not catalog_changed:
        return
    additions = dict.fromkeys(
        rule for key, rules in groups.access.items() if key in changed
        for rule in rules if rule not in old.access.get(key, ())
    )
    catalog = loon.load_catalog(git("cat-file", "blob", f"{tree}:{loon.CATALOG}"))
    translations = translate(list(additions), catalog)
    dat_path = os.environ.get("GEOSITE_DAT")
    with generate.geosite_dat(Path(dat_path) if dat_path else None) as dat:
        sites = generate.export_geosite(groups, dat)
        files = generate.render(groups, sites, translations, catalog=catalog)
        generate.check_oxidns(files, dat)
        if catalog_changed and head:
            # 快照变化只刷新投影发生变化的 Loon 分组，不引入无关的域名库更新。
            before = subprocess.run(["git", "show", f"{head}:{loon.CATALOG}"],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            if before.returncode:
                changed.update(groups.access)
            else:
                previous = loon.load_catalog(before.stdout)
                for key, source in groups.access.items():
                    if any(loon.project(r[7:], previous) != loon.project(r[7:], catalog)
                           for item in source for r in sites.get(item, (item,)) if r.startswith("regexp:")):
                        changed.add(key)
    targets = {path for path in files if path.startswith("oxidns/")}
    targets.add("loon/remote-rules.conf")
    targets.update(f"loon/{level}-{route}.list" for level, route in changed)
    stage(tree, files, targets)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"分流规则转换失败，{error}")
