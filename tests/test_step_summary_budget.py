from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest

from scripts.step_summary import append_step_summary, fit_summary


STEP_LIMIT = 1024 * 1024


class StepSummaryBudgetTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.summary = Path(workspace.name, "summary.md")
        self.report = Path(workspace.name, "full-report.md")

    def test_exact_fit_appends_the_original_bytes(self):
        content = "측정 결과\r\n".encode()
        self.report.write_bytes(content)
        prefix = b"x" * (STEP_LIMIT - len(content) - 1) + b"\n"
        self.summary.write_bytes(prefix)

        append_step_summary(self.summary, self.report, lambda _: self.fail("unexpected compact rendering"))

        self.assertEqual(self.summary.read_bytes(), prefix + content)
        self.assertEqual(self.report.read_bytes(), content)

    def test_compact_renderer_gets_only_the_remaining_byte_budget(self):
        compact = "요약\n".encode()
        content = compact + b"x"
        self.report.write_bytes(content)
        prefix = b"x" * (STEP_LIMIT - len(compact) - 1) + b"\n"
        self.summary.write_bytes(prefix)
        budgets = []

        def render(budget):
            budgets.append(budget)
            return compact

        append_step_summary(self.summary, self.report, render)

        self.assertEqual(budgets, [len(compact)])
        self.assertEqual(self.summary.read_bytes(), prefix + compact)
        self.assertEqual(self.report.read_bytes(), content)

    def test_no_space_preserves_all_existing_bytes(self):
        self.report.write_text("full markdown\n", encoding="utf-8")
        for size in (STEP_LIMIT, STEP_LIMIT + 1):
            with self.subTest(size=size):
                existing = b"p" * size
                self.summary.write_bytes(existing)
                append_step_summary(self.summary, self.report, lambda _: b"")
                self.assertEqual(self.summary.read_bytes(), existing)

    def test_unwritable_summary_leaves_the_complete_report_available(self):
        content = b"complete comparison report\n"
        self.report.write_bytes(content)
        self.summary.mkdir()
        log, diagnostics = StringIO(), StringIO()
        with redirect_stdout(log), redirect_stderr(diagnostics):
            append_step_summary(self.summary, self.report, lambda _: self.fail("unexpected compact rendering"))

        self.assertEqual(self.report.read_bytes(), content)
        self.assertTrue(self.summary.is_dir())
        self.assertEqual(log.getvalue(), "")
        self.assertIn("summary", diagnostics.getvalue().lower())

    def test_compact_rows_reserve_the_footer_and_preserve_utf8(self):
        heading = "## Bundle verification\n"
        footer = "See the complete report.\n"
        rows = ["| 결제🧾 | 30s |\n", "| 다음 &amp; 마지막 | 29s |\n"]
        first_only = fit_summary(STEP_LIMIT, heading, rows[:1], footer=footer)
        self.assertIn(rows[0].strip(), first_only.decode("utf-8"))
        self.assertIn(footer.strip(), first_only.decode("utf-8"))

        for budget in (len(first_only), len(first_only) + len(rows[1].encode()) - 1):
            with self.subTest(budget=budget):
                document = fit_summary(budget, heading, rows, footer=footer)
                self.assertLessEqual(len(document), budget)
                text = document.decode("utf-8")
                self.assertIn(footer.strip(), text)
                self.assertEqual([line for line in text.splitlines() if line.startswith("|")], [rows[0].strip()])

        for budget in (0, 1, 2, 3, 10):
            with self.subTest(tiny_budget=budget):
                document = fit_summary(budget, heading, rows, footer=footer)
                self.assertLessEqual(len(document), budget)
                self.assertFalse(any(line.startswith("|") for line in document.decode("utf-8").splitlines()))
