"""tools/sync_skills.py mirrors .agents/skills into .claude/skills (temp tree, never the real repo)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import repo_fixture  # noqa: F401  (puts tools/ on sys.path)
import sync_skills


class Sync(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        p = mock.patch.object(sync_skills, "ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)
        self.src, self.dst = self.root / ".agents/skills", self.root / ".claude/skills"

    def put(self, path: Path, text: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_add_overwrite_remove_and_source_untouched(self):
        self.put(self.src / "a/SKILL.md", "new")
        self.put(self.src / "b/SKILL.md", "b")
        self.put(self.dst / "a/SKILL.md", "old")
        self.put(self.dst / "stale/SKILL.md", "gone")
        before = {p: p.read_text() for p in self.src.rglob("*") if p.is_file()}
        self.assertEqual(sync_skills.main(), 0)
        self.assertEqual((self.dst / "a/SKILL.md").read_text(), "new")  # overwritten
        self.assertEqual((self.dst / "b/SKILL.md").read_text(), "b")  # added
        self.assertFalse((self.dst / "stale/SKILL.md").exists())  # stale removed
        self.assertEqual({p: p.read_text() for p in self.src.rglob("*") if p.is_file()}, before)
        self.assertFalse((self.dst / "a/SKILL.md").is_symlink())


if __name__ == "__main__":
    unittest.main()
