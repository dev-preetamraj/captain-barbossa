"""`captain report` pages a finished background crew's stored report, 64 KiB per call."""

import contextlib
import io
import os
from unittest.mock import patch

from captain_barbossa import cli
from captain_barbossa.commands import agents
from captain_barbossa.coordination import background, background_state, protocol
from captain_barbossa.coordination.crew import Crew
from captain_barbossa.foundation import runtime, sessions
from captain_barbossa.foundation.runtime import CaptainError
from tests.home_isolation import HERDR, SessionCase

PAGE = background_state.REPORT_PAGE


class BackgroundReportReaderTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HERDR))
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.enterContext(patch.object(runtime, "herdr"))
        self.errors = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(agents, "executable", return_value="/bin/codex"))
        self.enterContext(patch.object(background, "start"))

    def args(self, *extra):
        return cli.parser().parse_args(["--session", self.meta["id"], *extra])

    def finish(self, report, outcome="done"):
        """Run a background crew to this outcome and return what `wait` delivers."""
        args = self.args("crew", "--background", "--agent", "codex", "--task", "dig")
        with contextlib.redirect_stdout(io.StringIO()):
            agents.create_crew(args, self.pane, self.project)
        crew = Crew.resolve(sessions.read_session(self.project, self.meta["id"]), "jack")
        files = background_state.paths(background_state.stem(crew))
        with patch.object(background, "_execute", return_value=(outcome, report)):
            background.run(files["record"])
        self.assignment_id = protocol.active_assignment(crew)["id"]
        return protocol.wait(crew, 0)

    def page(self, offset=0):
        args = self.args("report", "--assignment", self.assignment_id, "--offset", str(offset))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            agents.report_crew(args, None, self.project)
        return out.getvalue()

    def read_all(self):
        text, offset = "", 0
        while True:
            page = background_state.read_report(self.directory, self.assignment_id, offset)
            self.assertLessEqual(len(page.text.encode()), PAGE)
            text += page.text
            if page.next is None:
                return text
            offset = page.next

    def test_clipped_delivery_names_the_reader_and_hides_the_path(self):
        delivery = self.finish("abc" * 3000)["summary"]
        self.assertIn(f"captain report --assignment {self.assignment_id} --offset 4000", delivery)
        self.assertNotIn(".report.md", delivery)
        self.assertNotIn(str(self.directory), delivery)

    def test_short_delivery_carries_no_reader_command(self):
        delivery = self.finish("slow path is X")["summary"]
        self.assertEqual(delivery, "slow path is X")

    def test_clipped_offset_counts_bytes_so_the_reader_resumes_where_it_stopped(self):
        report = "é" * 6000
        delivery = self.finish(report)["summary"]
        offset = int(delivery.rsplit("--offset ", 1)[1].rstrip(")"))
        self.assertEqual(offset, 8000)
        resumed = self.page(offset).removesuffix("\n")
        self.assertEqual(delivery.split("\n(truncated")[0] + resumed, report)

    def test_report_larger_than_a_page_is_read_in_bounded_pages_to_the_end(self):
        report = "".join(f"line {n}\n" for n in range(30000))
        self.finish(report)
        first = background_state.read_report(self.directory, self.assignment_id, 0)
        self.assertEqual((first.start, first.next, len(first.text.encode())), (0, PAGE, PAGE))
        self.assertIn(f"--offset {PAGE})", self.page(0).splitlines()[-1])
        self.assertEqual(self.read_all(), report)
        self.assertEqual(self.page(len(report) - 5), "9999\n"[-5:] + "\n")
        self.assertNotIn("more:", self.page(len(report) - 5))

    def test_pages_never_split_a_multibyte_character(self):
        report = "é" * 90000 + "漢" * 20000
        self.finish(report)
        self.assertEqual(self.read_all(), report)

    def test_offset_inside_a_character_moves_to_the_next_boundary(self):
        self.finish("aé" * 10)
        page = background_state.read_report(self.directory, self.assignment_id, 2)
        self.assertEqual((page.start, page.text), (3, "aé" * 9))

    def test_unknown_assignment_missing_report_and_bad_offsets_are_refused(self):
        self.finish("x" * 10)
        for assignment, offset in (("nope", 0), (self.assignment_id, 11)):
            with self.assertRaises(CaptainError):
                background_state.read_report(self.directory, assignment, offset)
        with self.assertRaises(CaptainError):
            self.page(-1)

    def test_failed_run_has_no_stored_report(self):
        self.finish("[background-failed] boom", outcome="failed")
        with self.assertRaisesRegex(CaptainError, "no stored report"):
            self.page()

    def test_cli_reads_without_herdr(self):
        self.finish("slow path is X")
        with (
            patch.object(cli, "current_pane", side_effect=AssertionError("needs no pane")),
            patch.object(cli, "active_project", return_value=self.project),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            code = cli.main(
                ["--session", self.meta["id"], "report", "--assignment", self.assignment_id]
            )
        self.assertEqual((code, out.getvalue()), (0, "slow path is X\n"), self.errors.getvalue())
