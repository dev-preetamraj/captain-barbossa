import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"


class ShellInstallationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.bin = root / "bin"
        self.bin.mkdir()
        self.tool_bin = root / "tool bin"
        self.tool_bin.mkdir()
        self.log = root / "calls"
        self.uv_stub = root / "uv"
        self.env = {
            "HOME": str(root),
            "PATH": str(self.bin),
            "TMPDIR": str(root),
            "LOG": str(self.log),
            "TOOL_BIN": str(self.tool_bin),
            "UV_STUB": str(self.uv_stub),
        }
        for utility in ("sh", "mktemp", "rm"):
            (self.bin / utility).symlink_to(shutil.which(utility, path=os.defpath))
        self.stub(
            self.uv_stub,
            """printf 'uv %s\\n' "$*" >> "$LOG"
case "$*" in
    'tool install --upgrade captain-barbossa')
        printf '#!/bin/sh\\nexit 0\\n' > "$TOOL_BIN/captain"
        /bin/chmod +x "$TOOL_BIN/captain"
        ;;
    'tool dir --bin') printf '%s\\n' "$TOOL_BIN" ;;
    'tool update-shell') exit 0 ;;
    *) exit 1 ;;
esac
""",
        )
        self.stub(
            self.bin / "curl",
            """printf 'curl %s\\n' "$4" >> "$LOG"
[ "$1" = '-LsSf' ] && [ "$2" = '-o' ] && [ "$4" = 'https://astral.sh/uv/install.sh' ] || exit 1
printf '%s\\n' 'printf "uv bootstrap\\n" >> "$LOG"' \\
    '/bin/mkdir -p "$UV_INSTALL_DIR"' '/bin/ln -s "$UV_STUB" "$UV_INSTALL_DIR/uv"' > "$3"
exit "${CURL_STATUS:-0}"
""",
        )

    @staticmethod
    def stub(path, body):
        path.write_text(f"#!/bin/sh\n{body}")
        path.chmod(0o755)

    def run_installer(self):
        return subprocess.run(
            ["/bin/sh"],
            input=INSTALLER.read_text(),
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_reuses_uv_and_leaves_path_alone_when_captain_is_available(self):
        (self.bin / "uv").symlink_to(self.uv_stub)
        self.env["PATH"] += f":{self.tool_bin}"

        result = self.run_installer()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.log.read_text().splitlines(),
            ["uv tool install --upgrade captain-barbossa", "uv tool dir --bin"],
        )

    def test_bootstraps_missing_uv_and_configures_path(self):
        result = self.run_installer()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.tool_bin / "captain").is_file())
        self.assertEqual(
            self.log.read_text().splitlines(),
            [
                "curl https://astral.sh/uv/install.sh",
                "uv bootstrap",
                "uv tool install --upgrade captain-barbossa",
                "uv tool dir --bin",
                "uv tool update-shell",
            ],
        )
        self.assertIn("Open a new terminal", result.stdout)

    def test_failed_uv_download_reports_error_without_running_the_payload(self):
        self.env["CURL_STATUS"] = "22"

        result = self.run_installer()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not download the uv installer", result.stderr)
        self.assertEqual(
            self.log.read_text().splitlines(), ["curl https://astral.sh/uv/install.sh"]
        )
