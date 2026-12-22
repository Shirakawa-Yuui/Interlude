"""V0.10：基础模板导出 ZIP，模板强调遵循原文且不提前揭示 / 改身份称呼。"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from mujian.server.cleaning import export_cleaning_template


class V10Tests(unittest.TestCase):
    def test_template_export_is_single_zip_with_top_folder(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            target = Path(td)
            first = export_cleaning_template(target)
            path = Path(first["export_path"])
            self.assertEqual(path.parent, target.resolve())
            self.assertEqual(path.name, "清洗包基础模板.zip")
            self.assertTrue(path.is_file())
            self.assertFalse((target / "清洗包基础模板").exists(), "不应再导出模板文件夹")
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
                self.assertIn("清洗包基础模板/LLM-规则包生成提示词.md", names)
                self.assertIn("清洗包基础模板/rulepack.schema.json", names)
                self.assertIn("清洗包基础模板/README.md", names)
                self.assertIn("清洗包基础模板/make_scc.ps1", names)
                prompt = zf.read("清洗包基础模板/LLM-规则包生成提示词.md").decode("utf-8")
            self.assertIn("严格遵循原文，不提前改身份称呼（重点）", prompt)
            self.assertIn("自报姓名或身份被原文揭示之前，一律按原文当前的称呼 / 代称 / 代号处理", prompt)
            self.assertIn("不要提前替换成真名、身份名、后续外号或关系称呼", prompt)
            self.assertIn("即使你已经从上下文、其他角色或常识知道真实身份，也不能提前改", prompt)
            second = export_cleaning_template(target)
            self.assertEqual(Path(second["export_path"]).name, "清洗包基础模板-2.zip")
            self.assertTrue(Path(second["export_path"]).is_file())

    def test_canonical_prompt_matches_template_requirement(self):
        for file in (
            ROOT / "assets" / "templates" / "cleaning-pack-base" / "LLM-规则包生成提示词.md",
            ROOT / "docs" / "llm-rulepack-prompt.md",
        ):
            text = file.read_text(encoding="utf-8")
            self.assertIn("严格遵循原文，不提前改身份称呼（重点）", text)
            self.assertIn("自报姓名或身份被原文揭示之前", text)
            self.assertNotIn("my-work.rulepack.json", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
