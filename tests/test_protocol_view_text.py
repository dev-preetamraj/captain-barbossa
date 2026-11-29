"""The Codex attachment launcher sanitizes errors before printing them."""

import unittest

from captain_barbossa import protocol_view


class AttachmentDiagnosticTests(unittest.TestCase):
    def test_terminal_controls_are_stripped(self):
        text = "a\x1b[2Jb\x1b]0;owned\x07c\x1b]8;;http://x\x1b\\d\x9be\rf\x00g\n\th"
        self.assertEqual(protocol_view.clean(text), "abcdefg\n\th")
