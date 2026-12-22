from fnmatch import fnmatchcase
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

import generate
import loon


class GroupTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def source(self, name, rules):
        (self.root / name).write_text(rules, encoding="utf-8")

    def test_group_order_selectors_and_deduplication(self):
        self.source("02-fast-AI.list", "# AI\ngeosite:example@!cn\nfull:cdn.example\n")
        self.source("02-fast-新闻.list", "full:cdn.example\nkeyword:news")
        self.source("00-cn-云.list", "geosite:example@cn")
        self.source("00-bulk-上传.list", "full:cdn.example")
        self.source("03-cn.list", "geosite:cn")
        self.source("04-fast.list", "domain:example")
        groups = generate.read_groups(self.root)
        files = generate.render(groups, {
            "geosite:example@cn": ["domain:example.cn"],
            "geosite:example@!cn": ["domain:example", "full:cdn.example"],
            "geosite:cn": ["domain:cn"],
        })
        expected = ["00-bulk", "00-cn", "02-fast", "03-cn", "04-fast"]
        for name in ("oxidns/sequence.yaml", "loon/remote-rules.conf"):
            self.assertEqual(re.findall(r"/(\d+-[a-z]+)\.list", files[name]), expected)
        self.assertEqual(files["loon/02-fast.list"].splitlines()[1:], [
            "DOMAIN-SUFFIX,example", "DOMAIN,cdn.example", "DOMAIN-KEYWORD,news",
        ])
        self.assertIn("full:cdn.example", files["oxidns/00-bulk.list"])
        self.assertIn("domain:example.cn", files["oxidns/00-cn.list"])
        self.assertIn("DOMAIN-SUFFIX,example\n", files["loon/04-fast.list"])

    def test_input_errors_are_not_ignored(self):
        for name, line in [
            ("bad.list", "domain:example"), ("01-bulk.list", "unknown:bad"),
            ("02-fast.list", "geosite:../bad"), ("04-fast.list", "full:"),
        ]:
            with self.subTest(name=name, line=line):
                self.source(name, line)
                with self.assertRaises(ValueError):
                    generate.read_groups(self.root)
                (self.root / name).unlink()

    def test_publish_preserves_manual_lists_and_removes_obsolete_groups(self):
        generate.publish(self.root, {"loon/01-bulk.list": generate.HEADER + "DOMAIN,old\n"})
        self.source("loon/Fast.list", "DOMAIN,manual")
        self.source("loon/02-fast.list", "DOMAIN,manual")
        with self.assertRaises(ValueError):
            generate.publish(self.root, {"loon/02-fast.list": generate.HEADER})
        self.assertTrue((self.root / "loon/01-bulk.list").exists())
        generate.publish(self.root, {"loon/03-cn.list": generate.HEADER + "DOMAIN,new\n"})
        self.assertFalse((self.root / "loon/01-bulk.list").exists())
        for name in ("Fast.list", "02-fast.list"):
            self.assertEqual((self.root / "loon" / name).read_text(), "DOMAIN,manual")


class LoonTests(unittest.TestCase):
    def test_unconverted_regex_keeps_group_and_full_expression(self):
        rule = r"regexp:(^|\.)oss-(cn-hongkong|us-[a-z]+-[0-9]+)\.example$"
        files = generate.render({("00", "bulk"): [rule, "geosite:cloud"]}, {
            "geosite:cloud": [r"regexp:^test\d+\.example$", "domain:storage.example"],
        })
        self.assertEqual(files["loon/00-bulk.list"].splitlines()[1:], ["DOMAIN-SUFFIX,storage.example"])
        self.assertIn(rule, files["oxidns/00-bulk.list"])
        self.assertEqual(files["loon/unconverted.txt"].splitlines()[1:], [
            "# 00-bulk.list", rule, r"regexp:^test\d+\.example$",
        ])

    def test_domain_and_subdomain_boundaries(self):
        self.assertEqual(loon.regex_rules(r"^up\.(a|b)\.example$"),
                         ["DOMAIN,up.a.example", "DOMAIN,up.b.example"])
        self.assertCountEqual(loon.regex_rules(r"(^|\.)cos\.(bj(-1|-fsi)?|sh)\.example$"), [
            f"DOMAIN-SUFFIX,cos.{region}.example" for region in ("bj", "bj-1", "bj-fsi", "sh")
        ])

    def test_wildcards_have_same_matches_as_original_regex(self):
        for pattern, names in [
            (r"^v[0-3]\.api\.upyun\.com$", ["v0.api.upyun.com", "v4.api.upyun.com", "a.v0.api.upyun.com"]),
            (r"(^|\.)s3\.cn-east-[12]\.example$", ["s3.cn-east-1.example", "a.b.s3.cn-east-2.example",
                                                  "s3.cn-east-3.example", "xs3.cn-east-1.example"]),
            (r".+\.awsdns-[0-9][0-9]\.com$", ["a.b.awsdns-42.com", "awsdns-42.com", "a.awsdns-4.com"]),
        ]:
            rules = loon.regex_rules(pattern)
            for name in names:
                with self.subTest(name=name):
                    matched = any(fnmatchcase(name, rule.split(",")[1]) for rule in rules)
                    self.assertEqual(matched, bool(re.search(pattern, name)))

    def test_no_widening_or_partial_expansion(self):
        for pattern in (r"^a|b$", r"(^|\.)s3\.[^.]+\.com$", r"^foo", r"^a?[0-9]+$", "^" + "(a|b)" * 13 + "$"):
            self.assertEqual(loon.regex_rules(pattern), [])
