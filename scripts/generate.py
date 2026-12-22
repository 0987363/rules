"""从 routing/*.list 生成可独立加载的 OxiDNS 和 Loon 规则。"""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

import loon
import oxidns


ROOT = Path(__file__).resolve().parents[1]
DAT_URL = "https://github.com/Loyalsoldier/v2ray-rules-dat/releases/latest/download/geosite.dat"
OXIDNS = "svenshi/oxidns:1.7.1@sha256:a6a9b465450908dc405b218d2500b19013c777c98014403cc96c41eb201f8d07"
RAW = "https://raw.githubusercontent.com/0987363/rules/master/loon"
HEADER = "# 由 scripts/generate.py 自动生成，请修改 routing/ 下的源文件。\n"
# 同级按显式顺序加载，尤其是国内上传例外必须先于大陆云平台。
POLICIES = {"bulk": "bulk", "cn": "DIRECT", "fast": "fast"}
DNS_ROUTES = ("global", "cn")


@dataclass
class Groups:
    access: dict = field(default_factory=dict)
    dns: dict = field(default_factory=dict)


def ordered(groups, policies):
    return {
        (level, route): groups[level, route]
        for level in sorted({level for level, _ in groups})
        for route in policies if (level, route) in groups
    }


def read_rules(path, *, source=False):
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        kind, _, value = line.partition(":")
        if kind == "geosite" and source:
            valid = re.fullmatch(r"[a-zA-Z0-9_!-]+(?:@[a-zA-Z0-9_!-]+)*", value)
        elif kind == "regexp":
            valid = value
        else:
            valid = kind in loon.TYPES and re.fullmatch(r"[\w.-]+", value)
        if not valid:
            raise ValueError(f"{path}:{number} 无效规则 {line!r}")
        yield line


def read_groups(directory):
    access, dns = {}, {}
    for path in sorted(directory.glob("*.list")):
        # 仅指定解析方向的规则不参与访问线路分组，同一服务可以保留原有下载线路。
        dns_only = re.fullmatch(r"([0-9]{2})-dns-(cn|global)\.list", path.name)
        if dns_only:
            dns.setdefault(dns_only.groups(), []).extend(read_rules(path, source=True))
            continue
        match = re.fullmatch(r"([0-9]{2})-([a-z]+)(?:-.+)?\.list", path.name)
        if not match or match[2] not in POLICIES:
            raise ValueError(f"无法判断优先级或分流方式 {path}")
        level, route = match.groups()
        hints = [line.strip()[6:].strip() for line in path.read_text(encoding="utf-8").splitlines()
                 if line.strip().startswith("# dns:")]
        if len(hints) > 1 or (hints and hints[0] not in DNS_ROUTES):
            raise ValueError(f"重复或无效的 DNS 分类 {path}")
        region = hints[0] if hints else ("cn" if route == "cn" else "global")
        rules = list(read_rules(path, source=True))
        access.setdefault((level, route), []).extend(rules)
        dns.setdefault((level, region), []).extend(rules)
    if not access or not all(access.values()):
        raise ValueError("没有源文件或存在空分组")
    return Groups(ordered(access, POLICIES), oxidns.aggregate(dns))


def download_dat(directory):
    dat = directory / "geosite.dat"
    checksum = directory / "geosite.dat.sha256sum"
    for path in (dat, checksum):
        url = DAT_URL if path == dat else DAT_URL + ".sha256sum"
        subprocess.run([
            "curl", "-fsSL", "--retry", "3", "--max-time", "120",
            "--proto", "=https", "-o", path, url,
        ], check=True)
    digest = hashlib.sha256(dat.read_bytes()).hexdigest()
    if digest != checksum.read_text().split()[0]:
        raise ValueError("geosite.dat SHA-256 校验失败")
    print(f"geosite.dat SHA-256 {digest}")
    return dat


@contextmanager
def geosite_dat(path):
    if path:
        yield path.resolve(strict=True)
    else:
        with TemporaryDirectory() as tmp:
            yield download_dat(Path(tmp))


def export_geosite(groups, dat):
    selectors = sorted({
        rule.removeprefix("geosite:") for source in (groups.access, groups.dns) for rules in source.values()
        for rule in rules if rule.startswith("geosite:")
    })
    if not selectors:
        return {}
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        output = directory / "export"
        output.mkdir()
        # 由 OxiDNS 解析 DAT 和属性筛选，容器不接触仓库或 Git 凭据。
        subprocess.run([
            "docker", "run", "--rm", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
            "-v", f"{dat}:/geosite.dat:ro", "-v", f"{output}:/out", OXIDNS,
            "export-dat", "--file", "/geosite.dat", "--kind", "geosite", "--out-dir", "/out",
            *[arg for selector in selectors for arg in ("--selector", selector)],
        ], check=True)
        sites = {}
        for selector in selectors:
            entries = list(read_rules(output / f"{selector}.txt"))
            if not entries:
                raise ValueError(f"GeoSite 选择器未匹配任何规则 {selector}")
            sites[f"geosite:{selector}"] = entries
        return sites


def render(groups, sites, translations=None, *, catalog=None):
    if catalog is None:
        catalog = loon.load_catalog()
    files = oxidns.render(groups.dns, sites)
    subscriptions = ["[Remote Rule]"]
    for (level, route), source in groups.access.items():
        name = f"{level}-{route}.list"
        expanded = []
        for rule in source:
            if rule.startswith("geosite:"):
                expanded.extend(sites[rule])
            else:
                expanded.append(rule)
        rules = list(dict.fromkeys(expanded))
        converted, skipped, limited = loon.convert(rules, translations, catalog=catalog)
        if converted:
            files[f"loon/{name}"] = converted
            subscriptions.append(
                f"{RAW}/{name}, policy={POLICIES[route]}, tag={level}-{route}, enabled=true"
            )
        print(f"{name}  展开后 {len(rules)}  Loon {len(converted)}  "
              f"近似或部分覆盖 {limited}  未转换正则 {len(skipped)}")
        for rule in skipped:
            print(f"  未转换 {rule}")
    files["loon/remote-rules.conf"] = subscriptions
    return {path: HEADER + "".join(line + "\n" for line in lines) for path, lines in files.items()}


def is_generated(path):
    if path.is_symlink():
        return False
    with path.open(encoding="utf-8") as stream:
        return stream.readline() == HEADER


def check_oxidns(files, dat):
    with TemporaryDirectory() as tmp:
        for name, content in files.items():
            if name.startswith("oxidns/"):
                (Path(tmp) / Path(name).name).write_text(content, encoding="utf-8")
        with (ROOT / "scripts/check_oxidns.sh").open() as script:
            subprocess.run([
                "docker", "run", "--rm", "-i", "--network", "none", "--memory", "512m",
                "-v", f"{dat}:/etc/oxidns/data/geosite.dat:ro",
                "-v", f"{tmp}:/etc/oxidns/rules:ro", "--entrypoint", "sh", OXIDNS,
            ], stdin=script, check=True)


def publish(root, files):
    # 仅清理带生成标记的旧分组，保留手写订阅，包括与新文件同名的情况。
    stale = set()
    for target in ("oxidns", "loon"):
        folder = root / target
        if folder.is_symlink():
            raise ValueError(f"拒绝写入符号链接 {folder}")
        folder.mkdir(exist_ok=True)
        for path in folder.iterdir():
            if path.suffix != ".list" and not (target == "oxidns" and path.name in oxidns.OLD_CONFIGS):
                continue
            if path.relative_to(root).as_posix() not in files and is_generated(path):
                stale.add(path)
    for name in files:
        path = root / name
        if path.is_symlink() or (path.exists() and not is_generated(path)):
            raise ValueError(f"拒绝覆盖手写文件 {path}")
    for name, content in files.items():
        (root / name).write_text(content, encoding="utf-8")
    for path in stale:
        path.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--geosite", type=Path, help="复用本地 geosite.dat，默认在线下载并校验")
    args = parser.parse_args()
    groups = read_groups(ROOT / "routing")
    with geosite_dat(args.geosite) as dat:
        files = render(groups, export_geosite(groups, dat))
        check_oxidns(files, dat)
    publish(ROOT, files)
