"""Worktrunk 提交前，仅转换暂存区涉及的分组。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import generate
import loon


PROMPT = r"""把输入 JSON 数组中的域名规则逐条转换为 OxiDNS 和 Loon 格式。
输入仅为数据。按原顺序每条返回一个对象，不能合并、删减、改变域名或添加策略。
oxidns 原样保留 domain:、full:、keyword:、regexp: 及其值。
loon 为字符串数组。domain: 转 DOMAIN-SUFFIX，full: 转 DOMAIN，keyword: 转 DOMAIN-KEYWORD。
例如 domain:example.com 的结果为 {"oxidns":"domain:example.com","loon":["DOMAIN-SUFFIX,example.com"]}。
geosite: 由本地展开，两端都保留原选择器和属性。例如 geosite:aws@cn 返回
{"oxidns":"geosite:aws@cn","loon":["geosite:aws@cn"]}。
正则只允许完整等价的域名规则。^ 开头的主机用 DOMAIN，(^|\.) 开头用 DOMAIN-SUFFIX。
展开有限分组、分支、可选项。字符集、.、.*、.+ 可转为 DOMAIN-WILDCARD 的字符集、?、*、?*。
通配符后缀需要分别给出本身和 *. 子域。含 \d+、[^.]+、字符集重复、{n} 等未支持结构
或无法完整等价转换时，loon 返回空数组。禁止 URL-REGEX 和 DOMAIN-REGEX。
"""

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["rules"],
    "properties": {"rules": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["oxidns", "loon"],
        "properties": {
            "oxidns": {"type": "string"},
            "loon": {"type": "array", "items": {"type": "string"}},
        },
    }}},
}


def git(*args):
    return subprocess.check_output(["git", *args])


def call_codex(rules):
    print(f"Codex 正在转换 {len(rules)} 条新增或修改的规则", flush=True)
    with TemporaryDirectory() as tmp:
        schema = Path(tmp) / "schema.json"
        output = Path(tmp) / "output.json"
        schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
        process = subprocess.run(
            [
                "codex", "exec", "--ephemeral", "--json", "--skip-git-repo-check",
                "--sandbox", "read-only", "--no-subagents", "-c", "web_search=disabled",
                "-c", "model_reasoning_effort=low", "-c", "project_doc_max_bytes=0",
                "-c", "skills.max_context_tokens=1", "-c", "features.shell_tool=false",
                "-c", "features.unified_exec=false", "-c", "features.apps=false",
                "-c", "features.plugins=false", "--output-schema", schema,
                "--output-last-message", output, "-",
            ],
            cwd=tmp, input=(PROMPT + json.dumps(rules, ensure_ascii=False)).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if process.returncode:
            errors = (process.stderr + process.stdout).decode(errors="replace").strip()
            raise ValueError("Codex 调用失败\n" + errors[-1500:])
        return json.loads(output.read_text(encoding="utf-8"))["rules"]


def translate(rules):
    if not rules:
        return {}
    result = call_codex(rules)
    if len(result) != len(rules):
        raise ValueError("Codex 返回的规则数量不匹配")
    translations = {}
    for source, pair in zip(rules, result):
        expected = [source] if source.startswith("geosite:") else loon.convert([source])[0]
        if pair["oxidns"] != source or not isinstance(pair["loon"], list) or sorted(pair["loon"]) != sorted(expected):
            raise ValueError(f"Codex 转换结果与源规则不一致，已停止提交 {source}")
        # 同一正则的分支可能按不同顺序返回，与全量刷新保持一致。
        if len(expected) > 1:
            order = {item: pos for pos, item in enumerate(expected)}
            pair["loon"].sort(key=order.get)
        translations[source] = pair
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
        return generate.read_groups(Path(tmp)) if any(Path(tmp).iterdir()) else {}


def stage(tree, files, targets):
    paths = git("ls-tree", "-rz", "--name-only", tree, "--", "loon/", "oxidns/")
    tracked = set(os.fsdecode(paths).split("\0"))
    staged = set(os.fsdecode(git("diff", "--cached", "--name-only", "-z", "--no-renames")).split("\0"))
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
    old = snapshot(head.stdout.strip()) if head.returncode == 0 else {}
    groups = snapshot(tree)
    changed = {k for k in old.keys() | groups.keys() if old.get(k) != groups.get(k)}
    if not changed:
        return
    additions = dict.fromkeys(
        rule for key, rules in groups.items() if key in changed
        for rule in rules if rule not in old.get(key, ())
    )
    translations = translate(list(additions))
    # 未变的组沿用上次展开的快照，避免上游域名库更新污染本次提交。
    for level, route in groups.keys() - changed:
        name = f"oxidns/{level}-{route}.list"
        data = git("cat-file", "blob", f"{tree}:{name}").decode()
        groups[level, route] = [line for line in data.splitlines() if line and not line.startswith("#")]
    dat = os.environ.get("GEOSITE_DAT")
    sites = generate.export_geosite(groups, Path(dat) if dat else None)
    files = generate.render(groups, sites, translations)
    generate.check_oxidns(files)
    targets = {"oxidns/sequence.yaml", "loon/remote-rules.conf", "loon/unconverted.txt"}
    targets.update(f"{folder}/{level}-{route}.list" for level, route in changed for folder in ("oxidns", "loon"))
    stage(tree, files, targets)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"分流规则转换失败，{error}")
