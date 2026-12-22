import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import generate
import staged


class StagedTests(unittest.TestCase):
    def setUp(self):
        # 每个用例独立建库，避免继承调用方的索引或工作区。
        env = patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        staged.git("init", "-q")
        staged.git("config", "user.name", "test")
        staged.git("config", "user.email", "test@example.invalid")
        staged.git("config", "core.hooksPath", "/dev/null")
        Path("routing").mkdir()
        self.source = Path("routing/02-fast-旧.list")
        self.source.write_text("domain:old.example\n", encoding="utf-8")
        Path("routing/03-cn.list").write_text("geosite:cn\n", encoding="utf-8")
        groups = generate.read_groups(Path("routing"))
        generate.publish(Path.cwd(), generate.render(groups, {"geosite:cn": ["domain:cn"]}))
        Path("loon/Fast.list").write_text("DOMAIN,manual.example\n", encoding="utf-8")
        staged.git("add", ".")
        staged.git("commit", "-qm", "fixture")
        for target in ("staged.call_codex", "generate.check_oxidns"):
            mock = patch(target)
            setattr(self, target.split(".")[1], mock.start())
            self.addCleanup(mock.stop)

    def test_partial_staging_and_merged_group(self):
        self.source.write_text("domain:new.example\n", encoding="utf-8")
        Path("routing/02-fast-新.list").write_text("full:cdn.example\n", encoding="utf-8")
        staged.git("add", "routing")
        self.source.write_text("domain:unstaged.example\n", encoding="utf-8")
        Path("loon/Fast.list").write_text("DOMAIN,edit.example\n", encoding="utf-8")
        self.call_codex.side_effect = lambda rules: [
            {"oxidns": r, "loon": [r.replace("domain:", "DOMAIN-SUFFIX,").replace("full:", "DOMAIN,")]}
            for r in rules
        ]
        staged.main()
        self.assertCountEqual(self.call_codex.call_args.args[0], ["domain:new.example", "full:cdn.example"])
        self.assertEqual(staged.git("show", ":routing/02-fast-旧.list"), b"domain:new.example\n")
        self.assertEqual(self.source.read_text(), "domain:unstaged.example\n")
        self.assertEqual(staged.git("show", ":loon/Fast.list"), b"DOMAIN,manual.example\n")
        self.assertEqual(Path("loon/Fast.list").read_text(), "DOMAIN,edit.example\n")
        self.assertEqual(staged.git("diff", "--cached", "--name-only", "--", "oxidns", "loon").splitlines(),
                         [b"loon/02-fast.list", b"oxidns/02-fast.list"])
        self.assertCountEqual(staged.git("show", ":loon/02-fast.list").splitlines()[1:],
                              [b"DOMAIN-SUFFIX,new.example", b"DOMAIN,cdn.example"])
        self.check_oxidns.assert_called_once()

    def test_comment_only(self):
        self.source.write_text("# comment\ndomain:old.example\n", encoding="utf-8")
        staged.git("add", "routing")
        staged.main()
        self.call_codex.assert_not_called()
        self.check_oxidns.assert_not_called()

    def test_deletion_removes_only_obsolete_outputs(self):
        self.source.unlink()
        staged.git("add", "-u")
        staged.main()
        self.call_codex.assert_not_called()
        for name in ("loon/02-fast.list", "oxidns/02-fast.list"):
            self.assertFalse(Path(name).exists())
        for name in ("loon/remote-rules.conf", "oxidns/sequence.yaml"):
            self.assertNotIn(b"02-fast.list", staged.git("show", ":" + name))
        self.assertTrue(Path("loon/Fast.list").exists())

    def test_wrong_translation_or_validation_failure_does_not_publish(self):
        self.source.write_text("full:host.example\n", encoding="utf-8")
        staged.git("add", "routing")
        tree = staged.git("write-tree")
        self.call_codex.return_value = [{"oxidns": "full:host.example", "loon": ["DOMAIN-SUFFIX,host.example"]}]
        with self.assertRaisesRegex(ValueError, "转换结果"):
            staged.main()
        self.call_codex.return_value = [{"oxidns": "full:host.example", "loon": ["DOMAIN,host.example"]}]
        self.check_oxidns.side_effect = ValueError("invalid")
        with self.assertRaisesRegex(ValueError, "invalid"):
            staged.main()
        self.assertEqual(tree, staged.git("write-tree"))
        self.assertFalse(staged.git("diff"))

    def test_protect_generated_edits_before_writing_any_files(self):
        self.source.unlink()
        staged.git("add", "routing")
        path = Path("oxidns/02-fast.list")
        path.write_text(generate.HEADER + "domain:manual.example\n", encoding="utf-8")
        for status in ("未暂存", "暂存内容"):
            tree = staged.git("write-tree")
            with self.assertRaisesRegex(ValueError, status):
                staged.main()
            self.assertEqual(tree, staged.git("write-tree"))
            self.assertTrue(Path("loon/02-fast.list").exists())
            staged.git("add", path)
