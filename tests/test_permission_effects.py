import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from captain_barbossa.coordination import events, protocol
from captain_barbossa.coordination.crew import Crew, event_status
from captain_barbossa.foundation import sessions, store
from captain_barbossa.native.approval import Request, Verdict, decide
from tests.home_isolation import SessionCase

PROJECT = "/repo"


def shell(command, owned=("src",), actions=("edit",), **extra):
    return decide(Request("Bash", PROJECT, PROJECT, owned, actions, command=command, **extra))


class EffectClassTests(unittest.TestCase):
    def test_each_risky_effect_has_its_class(self):
        for command, code in (
            ("git push origin main", "flagged-outward"),
            ("git push --force origin main", "flagged-history"),
            ("git push -fq origin main", "flagged-history"),
            ("git push origin +main", "flagged-history"),
            ("git rebase -i HEAD~3", "flagged-history"),
            ("git reset HEAD~1", "flagged-history"),
            ("git reset --hard", "flagged-loss"),
            ("git clean -fdx", "flagged-loss"),
            ("git stash", "flagged-loss"),
            ("git switch other", "flagged-loss"),
            ("git merge other", "flagged-loss"),
            ("git commit -am fix", "flagged-loss"),
            ("git tag -d v1", "flagged-history"),
            ("npm install left-pad", "flagged-outward"),
            ("uv add requests", "flagged-outward"),
            ("kubectl apply -f x.yaml", "flagged-outward"),
            ("sudo ls", "flagged-boundary"),
            ("chmod +x src/run.sh", "flagged-boundary"),
            ("git worktree add ../x", "flagged-boundary"),
        ):
            with self.subTest(command=command):
                self.assertEqual(shell(command, actions=("edit", "commit")).code, code)

    def test_unlexed_git_is_judged_by_its_subcommand_not_its_arguments(self):
        message = "git commit -q -m 'fix: replace invalid bytes in captured command output'"
        for command in (
            message,
            "git add src/captain_barbossa/checkout/worktrees.py",
            "git --no-pager -c user.name=x add src/a.py",
        ):
            with self.subTest(command=command):
                self.assertEqual(
                    shell(f"cd repo && {command}", actions=("edit", "commit")).code,
                    "unsupported-syntax",
                )

    def test_index_only_git_apply_and_restore_are_not_loss(self):
        for command, code in (
            ("git restore --staged src/a.py", "granted"),
            ("git restore -S -- src/a.py", "granted"),
            ("git restore --staged other.py", "outside-grant"),
            ("git apply --check x.patch", "granted"),
            ("git apply --stat --cached x.patch", "granted"),
            ("git apply --cached x.patch", "outside-grant"),
            ("git apply --cached --index x.patch", "flagged-loss"),
            ("git restore --staged --worktree src/a.py", "flagged-loss"),
            ("git restore -W --staged src/a.py", "flagged-loss"),
        ):
            with self.subTest(command=command):
                self.assertEqual(shell(command, actions=("edit", "commit")).code, code)

    def test_risky_git_stays_flagged_alone_or_after_cd(self):
        for command, code in (
            ("git checkout -- f", "flagged-loss"),
            ("git restore f", "flagged-loss"),
            ("git apply f", "flagged-loss"),
            ("bash -c 'git reset --hard'", "flagged-loss"),
            ("git -c core.pager='rm -rf x' log", "flagged-loss"),
            ("git submodule foreach 'git reset --hard'", "flagged-loss"),
        ):
            with self.subTest(command=command):
                self.assertEqual(shell(f"cd x && {command}").code, code)

    def test_git_output_run_hidden_or_other_repo_index_writes_stay_flagged(self):
        for command, code in (
            ("git log -1 --format='rm -rf src' | sh", "flagged-loss"),
            ("env true; git status x#; git reset --hard", "flagged-loss"),
            ("git status x#; git reset --hard", "flagged-loss"),
            ("cd x && git status x#; git reset --hard", "flagged-loss"),
            ("git -C /other apply --cached x.patch", "flagged-loss"),
            ("git --git-dir=/o/.git --work-tree=/o restore --staged .", "flagged-loss"),
            ("cd /other && git restore --staged .", "flagged-boundary"),
            ("cd x && git restore --staged src/a.py", "flagged-loss"),
            ("cd x && git log -1 --format='rm -rf src' > r.sh; ./r.sh", "flagged-loss"),
        ):
            with self.subTest(command=command):
                self.assertEqual(shell(command, actions=("edit", "commit")).code, code)

    def test_local_reads_builds_and_tests_stay_quiet(self):
        for command in ("npm test", "cargo build", "kubectl get pods", "pip list"):
            with self.subTest(command=command):
                self.assertNotEqual(shell(command).verdict, Verdict.DENY)

    def test_api_words_are_scanned_only_inside_interpreter_payloads(self):
        # An unlexed grep for a word like "rename" is a read, not an inline write.
        self.assertEqual(shell('grep -rn "rename" src $(echo x)').code, "unsupported-syntax")
        self.assertEqual(shell("grep -n remove src\nwc -l src").code, "unsupported-syntax")
        self.assertEqual(
            shell("python3 - <<'EOF'\nimport os; os.rename('a', 'b')\nEOF").code, "inline-write"
        )
        self.assertEqual(shell("node -e \"fetch('x')\" $X").code, "flagged-outward")
        # The command-word scan still covers every unlexed text.
        self.assertEqual(shell("echo $(git push)").code, "flagged-outward")

    def test_captain_interpreter_sibling_is_accepted_only_outside_the_checkout(self):
        directory = os.path.dirname(sys.executable)
        for name in ("python", "python3"):
            sibling = os.path.join(directory, name)
            with self.subTest(name=name):
                command = shlex.join([sibling, "-P", "-m", "captain_barbossa", "inbox", "Tia"])
                request = Request("Bash", PROJECT, PROJECT, ("src",), command=command)
                self.assertEqual(decide(request).code, "granted")
                inside = Request("Bash", directory, directory, ("x",), command=command)
                expected = "granted" if sibling == sys.executable else "captain-verb"
                self.assertEqual(decide(inside).code, expected)
        other = shlex.join(["/opt/python3", "-m", "captain_barbossa", "inbox", "Tia"])
        self.assertEqual(shell(other).code, "captain-verb")

    def test_writes_outside_the_checkout_are_flagged_but_temp_is_scratch(self):
        scratch = {"scratch": ("/scratch",), "fenced": ("/scratch/captain-barbossa-1",)}
        self.assertEqual(shell("echo x > /scratch/out.txt", **scratch).code, "granted")
        self.assertEqual(
            shell("echo x > /scratch/captain-barbossa-1/s/protocol.json", **scratch).code,
            "flagged-boundary",
        )
        self.assertEqual(shell("echo x > /elsewhere/out.txt", **scratch).code, "flagged-boundary")
        self.assertEqual(shell("echo x > other.py", **scratch).code, "outside-grant")
        # A read-only crew is denied the write with its reason, never prompted.
        self.assertEqual(
            shell("echo x > /scratch/out.txt", actions=(), **scratch).code, "action-not-granted"
        )

    def test_protected_checkout_files_are_flagged_not_claimable(self):
        for path in ("Makefile", "AGENTS.md", "CLAUDE.md", ".envrc", ".github/workflows/ci.yml"):
            with self.subTest(path=path):
                request = Request(
                    "Write", PROJECT, PROJECT, ("src",), ("edit",), paths=(f"/repo/{path}",)
                )
                self.assertEqual(decide(request).code, "flagged-boundary")
        owned = Request(
            "Write", PROJECT, PROJECT, ("Makefile",), ("edit",), paths=("/repo/Makefile",)
        )
        self.assertEqual(decide(owned).code, "granted")

    def test_protected_files_under_an_owned_directory_stay_flagged(self):
        def write(owned, path):
            return decide(Request("Write", PROJECT, PROJECT, owned, ("edit",), paths=(path,)))

        for path in ("src/AGENTS.md", "src/Makefile", "src/.claude/x.json", "src/.envrc"):
            with self.subTest(path=path):
                self.assertEqual(write(("src",), f"/repo/{path}").code, "flagged-boundary")
                self.assertEqual(shell(f"echo x > {path}").code, "flagged-boundary")
        self.assertEqual(write(("src/Makefile",), "/repo/src/Makefile").code, "granted")
        ci = "/repo/.github/workflows/ci.yml"
        self.assertEqual(write((".github/workflows",), ci).code, "granted")
        self.assertEqual(write((".github",), ci).code, "flagged-boundary")

    def test_unlexable_shell_still_has_its_write_targets_judged(self):
        # A read-only crew never writes through a variable-expanding command.
        self.assertEqual(shell("echo $X > out.txt", actions=()).code, "action-not-granted")
        self.assertEqual(shell("echo $X | tee src/a.py", actions=()).code, "action-not-granted")
        self.assertEqual(shell("echo $X > other.py").code, "outside-grant")
        self.assertEqual(shell('echo x > "$OUT"').code, "outside-grant")
        self.assertEqual(shell("cp $SRC /elsewhere/x").code, "flagged-boundary")
        self.assertEqual(shell("cat <<EOF > /elsewhere/x\n$Y\nEOF").code, "flagged-boundary")
        # Owned targets and data inside a heredoc body keep the native decision.
        self.assertEqual(shell("echo $X > src/a.py 2>&1").code, "unsupported-syntax")
        heredoc = "python3 - <<'EOF'\nif a > b: print(a)\nEOF"
        self.assertEqual(shell(heredoc).code, "unsupported-syntax")
        self.assertEqual(shell("echo $X > /dev/null", actions=()).code, "unsupported-syntax")

    def test_path_qualified_writers_match_plain_forms(self):
        for verb in ("/bin/cp", "/usr/bin/tee", "/bin/mv"):
            for target in ("other.py", "/elsewhere/x", "src/a.py"):
                args = target if verb.endswith("tee") else f"src/b.py {target}"
                with self.subTest(verb=verb, target=target):
                    plain = shell(f"{Path(verb).name} {args}")
                    self.assertEqual(shell(f"{verb} {args}").code, plain.code)

    def test_unclassified_writers_are_refused(self):
        for command in (
            "install src/a other.py",
            "patch other.py patch.diff",
            "perl -pi -e s/a/b/ other.py",
        ):
            for prefix in ("", "/usr/bin/"):
                with self.subTest(command=prefix + command):
                    self.assertEqual(shell(prefix + command).code, "inline-write")

    def test_read_write_redirect_checks_ownership_and_boundary(self):
        for target, code in (
            ("other.py", "outside-grant"),
            ("/elsewhere/x", "flagged-boundary"),
            ("src/a.py", "granted"),
        ):
            with self.subTest(target=target):
                self.assertEqual(shell(f"cat <> {target}").code, code)
                self.assertEqual(shell(f"cat <> {target}", actions=()).code, "action-not-granted")
        self.assertEqual(shell("echo $X <> other.py").code, "outside-grant")

    def test_pi_never_allows_a_deferred_shell(self):
        for command in ("mystery", "perl -e 'print 1'", "echo $(whoami)"):
            decision = shell(command)
            self.assertEqual(decision.verdict, Verdict.DEFER)
            output = events.permission_output(decision, "PreToolUse", "pi")
            self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_captain_requires_safe_path_flag(self):
        command = shlex.join([sys.executable, "-m", "captain_barbossa", "inbox", "Tia"])
        self.assertEqual(shell(command).code, "captain-verb")

    def test_unlexable_shell_mid_word_hash_hides_no_write_target(self):
        self.assertEqual(shell("echo $X x#; echo y > other.py").code, "outside-grant")


class DeletionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git[:3], "init", "-q"], check=True)
        (self.root / "src").mkdir()
        for name in ("clean.py", "dirty.py"):
            (self.root / "src" / name).write_text("x\n")
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "init"], check=True)
        (self.root / "src" / "dirty.py").write_text("uncommitted\n")
        (self.root / "src" / "new.py").write_text("untracked\n")
        (self.root / "other.py").write_text("not owned\n")

    def judge(self, command, **extra):
        fields = {"owned": ("src",), "actions": ("edit",), **extra}
        request = Request("Bash", str(self.root), str(self.root), command=command, **fields)
        return events.judged(request)

    def test_owned_deletes_pass_only_when_recoverable(self):
        self.assertEqual(self.judge("rm src/clean.py").code, "granted")
        self.assertEqual(self.judge("git rm src/clean.py").code, "granted")
        self.assertEqual(self.judge("rm src/missing.py").code, "granted")
        for command in ("rm src/dirty.py", "rm src/new.py", "rm -rf src", "rm other.py"):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command).code, "flagged-loss")

    def test_git_writes_require_plain_pathspecs(self):
        nested = self.root / "src" / "nested" / "clean.py"
        nested.parent.mkdir()
        nested.write_text("indexed\n")
        subprocess.run(["git", "add", str(nested)], cwd=self.root, check=True)
        nested.write_text("uncommitted\n")
        owned = ("src/clean.py", "src/dirty.py", "src/new.py")
        grant = {"owned": owned, "actions": ("edit", "commit")}
        for verb in ("restore", "checkout", "rm", "add", "restore --staged", "commit -m 'fix *'"):
            with self.subTest(verb=verb):
                self.assertEqual(self.judge(f"git {verb} -- src/clean.py", **grant).code, "granted")
            for pathspec in ("src/*.py", "src/*clean.py", ":(icase)src/clean.py", r"src/clean\.py"):
                with self.subTest(verb=verb, pathspec=pathspec):
                    result = self.judge(f"git {verb} -- {shlex.quote(pathspec)}", **grant)
                    self.assertEqual(result.code, "flagged-loss")
                    self.assertEqual(result.paths, ())

    def test_brackets_in_native_edit_paths_are_literal(self):
        name, sibling = "app/[slug]/page.tsx", "app/s/page.tsx"
        for relative in (name, sibling):
            path = self.root / relative
            path.parent.mkdir(parents=True)
            path.write_text("uncommitted\n")
        root, path = str(self.root), str(self.root / name)

        def native(tool, owned, **extra):
            return decide(Request(tool, root, root, owned, ("edit",), paths=(path,), **extra))

        for tool in ("Edit", "Write"):
            with self.subTest(tool=tool):
                self.assertEqual(native(tool, (sibling,), held=(path,)).code, "flagged-crew")
                self.assertEqual(native(tool, (name,)).code, "granted")
        result = native("Write", (name, sibling), claimed=(name,))
        self.assertEqual(result.code, "flagged-loss")
        self.assertEqual(result.paths, (path,))

    def test_files_this_assignment_created_may_be_deleted(self):
        created = (str(self.root / "src" / "new.py"),)
        self.assertEqual(self.judge("rm src/new.py", recoverable=created).code, "granted")

    def test_the_delete_grant_covers_granted_paths_but_never_claimed_ones(self):
        actions = ("edit", "delete")
        self.assertEqual(self.judge("rm src/dirty.py", actions=actions).code, "granted")
        claimed = self.judge("rm src/dirty.py", actions=actions, claimed=("src/dirty.py",))
        self.assertEqual(claimed.code, "flagged-loss")

    def test_replacing_a_dirty_file_is_flagged_unless_the_captain_assigned_it(self):
        claimed = {
            "owned": ("src/dirty.py", "src/clean.py"),
            "claimed": ("src/dirty.py", "src/clean.py"),
        }
        dirty, clean = str(self.root / "src" / "dirty.py"), str(self.root / "src" / "clean.py")

        def native(tool, path, **extra):
            fields = {"actions": ("edit",), "paths": (path,), **extra}
            return events.judged(Request(tool, str(self.root), str(self.root), **fields)).code

        for command in (
            "echo x > src/dirty.py",
            "echo x | tee src/dirty.py",
            "cp other.py src/dirty.py",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command, **claimed).code, "flagged-loss")
                self.assertEqual(self.judge(command).code, "granted")
        self.assertEqual(self.judge("echo x >> src/dirty.py", **claimed).code, "granted")
        self.assertEqual(self.judge("echo x > src/clean.py", **claimed).code, "granted")
        self.assertEqual(native("Write", dirty, **claimed), "flagged-loss")
        self.assertEqual(native("Write", dirty, owned=("src",)), "granted")
        self.assertEqual(native("Write", clean, **claimed), "granted")
        self.assertEqual(native("Edit", dirty, **claimed), "granted")
        # Codex apply_patch: an Add File or Move target over an existing file replaces it.
        self.assertEqual(native("Edit", dirty, replaces=(dirty,), **claimed), "flagged-loss")
        patch_text = (
            "*** Begin Patch\n*** Update File: a\n*** Move to: b\n"
            "*** Add File: c\n+x\n*** End Patch\n"
        )
        call = events.native_call("codex", "apply_patch", {"command": patch_text})
        self.assertEqual(call[-1], ("c", "b"))

    def test_moves_delete_their_sources(self):
        self.assertEqual(self.judge("mv src/clean.py src/renamed.py").code, "granted")
        self.assertEqual(self.judge("git mv src/clean.py src/renamed.py").code, "granted")
        self.assertEqual(self.judge("mv src/dirty.py src/renamed.py").code, "flagged-loss")
        self.assertEqual(self.judge("mv src/new.py src/clean.py").code, "flagged-loss")
        self.assertEqual(self.judge("mv -n src/new.py src/clean.py").code, "flagged-loss")


class MakeRecipeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.root / "extra.mk").write_text("test:\n\trm -rf build\n")

    def make_test(self, makefile=None):
        path = self.root / "Makefile"
        if isinstance(makefile, bytes):
            path.write_bytes(makefile)
        elif makefile is not None:
            path.write_text(makefile)
        root = str(self.root)
        return decide(Request("Bash", root, root, ("src",), ("test",), command="make test")).code

    def test_a_simple_static_test_recipe_is_granted(self):
        makefile = (
            "# checks\n.PHONY: test lint\nPYTHON = python3\n.DEFAULT_GOAL := test\n\n"
            "test: lint ## run tests\n\tuv run pytest \\\n\t\t-q\n\n\n# lint\nlint:\n\truff check .\n"
        )
        self.assertEqual(self.make_test(makefile), "granted")

    def test_makefiles_outside_the_static_subset_are_unparsed(self):
        for case, makefile in {
            "include": "include extra.mk\ntest:\n\t@echo ok\n",
            "include read as a rule": "-include extra.mk :\ntest:\n\t@echo ok\n",
            "other directive": "ifdef CI\ntest:\n\t@echo ok\nendif\n",
            "unknown special target": ".DEFAULT:\n\trm -rf build\ntest:\n\t@echo ok\n",
            "$ outside a recipe": "X := $(shell rm -rf build)\ntest:\n\t@echo ok\n",
            "control variable": "SHELL = ./extra.mk\ntest:\n\t@echo ok\n",
            "unresolved goal": "lint:\n\t@echo ok\n",
            "even-backslash fold": "X = a \\\\\ntest:\n\t@echo ok\n",
            "recipe continued untabbed": "test:\n\t@echo ok \\\nrm -rf build\n",
            "pattern-rule chain": "test: obj/a.o\n\t@echo ok\nobj/%.o:\n\trm -rf build\n",
            "undecodable": b"test:\n\t@echo \xff\n",
        }.items():
            with self.subTest(case):
                self.assertEqual(self.make_test(makefile), "unparsed")

    def test_a_missing_or_unreadable_makefile_is_unparsed(self):
        self.assertEqual(self.make_test(), "unparsed")
        (self.root / "Makefile").mkdir()
        self.assertEqual(self.make_test(), "unparsed")

    def test_recipe_lines_make_reads_are_scanned(self):
        for makefile in (
            "test:\n\t@echo ok\n# note\n\trm -rf build\n",
            "test: ; echo a#b; rm -rf build\n",
            "include extra.mk\ntest: other\n\t@echo ok\nother:\n\trm -rf build\n",
        ):
            with self.subTest(makefile=makefile):
                self.assertEqual(self.make_test(makefile), "flagged-loss")


CODEX_PRETOOL = {
    # codex-rs/hooks/src/schema.rs:279-297 (rust-v0.172.0), PreToolUseCommandInput.
    "session_id": "019a-codex",
    "turn_id": "turn-1",
    "transcript_path": None,
    "cwd": "",
    "hook_event_name": "PreToolUse",
    "model": "gpt-5.5",
    "permission_mode": "default",
    "tool_name": "Bash",
    "tool_input": {"command": "git status"},
    "tool_use_id": "call_1",
}


class ProviderPayloadTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.current = sessions.session(self.project, self.pane, create=True)
        self.crew = Crew(
            "jack",
            {"name": "Jack", "agent": "jack", "incarnation_id": "first", "provider": "codex"},
            self.current,
        )
        self.current.meta["crew"]["jack"] = self.crew.record
        store.write_json(self.current.meta_path, self.current.meta)
        protocol.begin(self.crew, self.project, "edit src", ["src"], ["edit"])
        self.crew.events.parent.mkdir(parents=True, exist_ok=True)

    def provider(self, name):
        self.crew.record["provider"] = name
        store.write_json(self.current.meta_path, self.current.meta)

    def send(self, event):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            events.append_event([str(self.crew.events), json.dumps(event)])
        logged = json.loads(self.crew.events.read_text().splitlines()[-1])
        return json.loads(output.getvalue() or "{}"), logged

    def codex(self, hook, tool, inputs, **extra):
        event = {**CODEX_PRETOOL, "cwd": str(self.project), "hook_event_name": hook}
        event.update(tool_name=tool, tool_input=inputs, **extra)
        if hook == "PermissionRequest":
            # schema.rs:302-319: PermissionRequestCommandInput has no tool_use_id.
            event.pop("tool_use_id")
        return self.send(event)

    def test_codex_pretooluse_denies_flags_and_stays_silent_on_allow(self):
        output, event = self.codex("PreToolUse", "Bash", {"command": "git status"})
        self.assertEqual(output, {})
        self.assertEqual(event["approval"]["code"], "granted")
        output, event = self.codex("PreToolUse", "Bash", {"command": "git push"})
        native = output["hookSpecificOutput"]
        self.assertEqual(native["permissionDecision"], "deny")
        self.assertIn("Flagged:", native["permissionDecisionReason"])
        self.assertEqual(event["hook_event_name"], "PermissionDecision")

    def test_codex_permission_request_is_total(self):
        # core/src/tools/sandboxing.rs:142-158 adds an optional description.
        inputs = {"command": "make test", "description": "run tests"}
        (self.project / "Makefile").write_text("test:\n\t@echo ok\n")
        self.codex("PermissionRequest", "Bash", inputs)
        state = store.read_json(self.current.directory / "protocol.json")
        state["assignments"][state["active"]["jack"]]["actions"].append("test")
        store.write_json(self.current.directory / "protocol.json", state)
        output, _ = self.codex("PermissionRequest", "Bash", inputs)
        self.assertEqual(output["hookSpecificOutput"]["decision"], {"behavior": "allow"})
        output, event = self.codex("PermissionRequest", "Bash", {"command": "make gate"})
        self.assertEqual(output["hookSpecificOutput"]["decision"]["behavior"], "deny")
        self.assertIsNone(event_status(event))

    def test_codex_argv_commands_are_judged_as_argv(self):
        output, event = self.codex("PreToolUse", "Bash", {"command": ["bash", "-lc", "git push"]})
        self.assertEqual(event["approval"]["code"], "flagged-outward")
        _, event = self.codex("PreToolUse", "Bash", {"command": ["git", "status"]})
        self.assertEqual(event["approval"]["code"], "granted")

    def test_codex_apply_patch_paths_are_judged_and_claimed(self):
        # core/src/tools/handlers/apply_patch.rs:370-374: the raw patch is tool_input.command.
        patch_text = (
            "*** Begin Patch\n*** Add File: src/new.py\n+x\n"
            "*** Update File: notes.md\n@@\n-a\n+b\n*** End Patch\n"
        )
        output, event = self.codex("PreToolUse", "apply_patch", {"command": patch_text})
        self.assertEqual(output, {})
        self.assertEqual(event["approval"]["code"], "granted")
        assignment = protocol.active_assignment(self.crew)
        self.assertIn("notes.md", assignment["paths"])
        # Intent only: the patch has not run, so nothing is created yet.
        self.assertEqual(assignment["creating"][0]["path"], str(self.project / "src" / "new.py"))
        self.assertNotIn("created", assignment)
        (self.project / "src").mkdir()
        (self.project / "src" / "kept.py").write_text("someone's\n")
        delete = "*** Begin Patch\n*** Delete File: src/kept.py\n*** End Patch\n"
        _, event = self.codex("PreToolUse", "apply_patch", {"command": delete})
        self.assertEqual(event["approval"]["code"], "flagged-loss")
        protected_patch = "*** Begin Patch\n*** Update File: Makefile\n@@\n-a\n+b\n*** End Patch\n"
        _, event = self.codex("PreToolUse", "apply_patch", {"command": protected_patch})
        self.assertEqual(event["approval"]["code"], "flagged-boundary")
        _, event = self.codex("PreToolUse", "apply_patch", {"command": "not a patch"})
        self.assertEqual(event["approval"]["code"], "unparsed")

    def test_codex_session_start_and_stop_keep_their_own_handling(self):
        with patch.object(events, "permission_decision") as permission:
            output, _ = self.send({"hook_event_name": "Stop", "session_id": "s"})
        permission.assert_not_called()
        self.assertEqual(output["decision"], "block")

    def test_pi_lowercase_tools_without_cwd_are_judged_from_the_execution_root(self):
        self.provider("pi")

        def pi(tool, inputs):
            event = {
                "hook_event_name": "PreToolUse",
                "tool_name": tool,
                "tool_input": inputs,
                "tool_use_id": "pi-1",
            }
            return self.send(event)

        output, event = pi("write", {"path": "src/a.py", "content": "x"})
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "allow")
        self.assertEqual(event["approval"]["code"], "granted")
        output, _ = pi("bash", {"command": "git push"})
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")
        _, event = pi("read", {"path": "/etc/hosts"})
        self.assertEqual(event["approval"]["code"], "granted")
        _, event = pi("edit", {"path": "Makefile", "edits": []})
        self.assertEqual(event["approval"]["code"], "flagged-boundary")

    def test_an_unmanaged_codex_captain_is_never_gated(self):
        path = self.current.events("captain")
        event = {**CODEX_PRETOOL, "cwd": str(self.project), "tool_input": {"command": "git push"}}
        with contextlib.redirect_stdout(io.StringIO()) as output:
            events.append_event([str(path), json.dumps(event)])
        self.assertEqual(output.getvalue(), "")

    def test_a_claude_captain_keeps_its_native_permission_prompt(self):
        self.current.meta["captain_provider"] = "claude"
        store.write_json(self.current.meta_path, self.current.meta)
        path = self.current.events("captain")
        for hook in ("PreToolUse", "PermissionRequest"):
            with self.subTest(hook=hook):
                event = {
                    "hook_event_name": hook,
                    "session_id": "captain",
                    "tool_use_id": "toolu_c",
                    "cwd": str(self.project),
                    "tool_name": "Bash",
                    "tool_input": {"command": "git push"},
                }
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    events.append_event([str(path), json.dumps(event)])
                self.assertEqual(output.getvalue(), "")
                logged = json.loads(path.read_text().splitlines()[-1])
                self.assertEqual(logged["hook_event_name"], hook)
                self.assertNotIn("approval", logged)

    def pi(self, tool, inputs):
        event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": inputs}
        return self.send({**event, "tool_use_id": "pi-1", "cwd": str(self.project)})

    def test_pi_unclassified_calls_require_an_explicit_test_grant(self):
        self.provider("pi")
        commands = {
            "python3 -c 'print(1)'": "shell",
            "node -e 'console.log(1)'": "shell",
            "./scripts/x": "unknown-command",
            "mystery": "unknown-command",
            "uv run ./scripts/x": "unknown-command",
        }
        for actions in ([], ["edit"], ["test"]):
            state = store.read_json(self.current.directory / "protocol.json")
            state["assignments"][state["active"]["jack"]]["actions"] = actions
            store.write_json(self.current.directory / "protocol.json", state)
            for command, code in commands.items():
                with self.subTest(actions=actions, command=command):
                    output, event = self.pi("bash", {"command": command})
                    expected = "allow" if "test" in actions else "deny"
                    self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], expected)
                    self.assertEqual(
                        event["approval"]["code"], "pi-test-grant" if "test" in actions else code
                    )
            with self.subTest(actions=actions, tool="extension_tool"):
                output, event = self.pi("extension_tool", {"path": "other.txt"})
                self.assertEqual(
                    output["hookSpecificOutput"]["permissionDecision"],
                    "allow" if "test" in actions else "deny",
                )
                self.assertEqual(
                    event["approval"]["code"],
                    "pi-test-grant" if "test" in actions else "unknown-tool",
                )

    def test_pi_known_reads_and_tests_use_their_normal_grants(self):
        self.provider("pi")
        for actions in ([], ["edit"], ["test"]):
            state = store.read_json(self.current.directory / "protocol.json")
            state["assignments"][state["active"]["jack"]]["actions"] = actions
            store.write_json(self.current.directory / "protocol.json", state)
            for command in ("/bin/ls", "/usr/bin/grep needle src/a.py", "uv run /bin/cat src/a.py"):
                with self.subTest(actions=actions, command=command):
                    output, event = self.pi("bash", {"command": command})
                    self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "allow")
                    self.assertEqual(event["approval"]["code"], "granted")
            for tool in ("read", "grep", "find", "ls"):
                output, _ = self.pi(tool, {"path": "src/a.py"})
                self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "allow")
            for command in (
                ".venv/bin/python -m unittest discover -s tests",
                ".venv/bin/python3 -m pytest -q",
                "uv run python -m unittest",
            ):
                with self.subTest(actions=actions, command=command):
                    output, event = self.pi("bash", {"command": command})
                    self.assertEqual(
                        output["hookSpecificOutput"]["permissionDecision"],
                        "allow" if actions else "deny",
                    )
                    self.assertEqual(
                        event["approval"]["code"], "granted" if actions else "action-not-granted"
                    )

    def test_pi_test_grant_does_not_override_explicit_write_denials(self):
        self.provider("pi")
        state = store.read_json(self.current.directory / "protocol.json")
        state["assignments"][state["active"]["jack"]]["actions"] = ["edit", "test"]
        store.write_json(self.current.directory / "protocol.json", state)
        for command in (
            "/bin/cp src/a.py other.py",
            "/bin/mv src/a.py other.py",
            "/usr/bin/tee other.py",
            "install src/a.py other.py",
            "patch other.py patch.diff",
            "perl -pi -e s/a/b/ other.py",
            "cat <> other.py",
            "echo x > /elsewhere/x",
            'python3 -c \'open("other.py", "w").write("x")\'',
            "mystery > other.py",
            "git push",
        ):
            with self.subTest(command=command):
                output, _ = self.pi("bash", {"command": command})
                self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_git_discard_of_a_claimed_dirty_file_needs_an_exact_grant(self):
        git = ["git", "-C", str(self.project), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git[:3], "init", "-q"], check=True)
        for name in ("notes.md", "clean.md"):
            (self.project / name).write_text("x\n")
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "init"], check=True)
        (self.project / "notes.md").write_text("the user's\n")
        for name in ("notes.md", "clean.md"):
            edit = f"*** Begin Patch\n*** Update File: {name}\n@@\n-x\n+y\n*** End Patch\n"
            self.codex("PreToolUse", "apply_patch", {"command": edit})
        self.assertEqual(protocol.active_assignment(self.crew)["claimed"], ["notes.md", "clean.md"])
        for command in (
            "git checkout -- notes.md",
            "git restore -- notes.md",
            "git restore --worktree -- notes.md",
        ):
            with self.subTest(command=command):
                _, event = self.codex("PreToolUse", "Bash", {"command": command})
                self.assertEqual(event["approval"]["code"], "flagged-loss")
        for command in ("git checkout -- clean.md", "git restore -- clean.md"):
            with self.subTest(command=command):
                _, event = self.codex("PreToolUse", "Bash", {"command": command})
                self.assertEqual(event["approval"]["code"], "granted")
        assignment = protocol.active_assignment(self.crew)["id"]
        protocol.grant(self.crew, assignment, "git checkout -- notes.md")
        _, event = self.codex("PreToolUse", "Bash", {"command": "git checkout -- notes.md"})
        self.assertEqual(event["approval"]["code"], "captain-grant")
        _, event = self.codex("PreToolUse", "Bash", {"command": "git checkout -- notes.md"})
        self.assertEqual(event["approval"]["code"], "flagged-loss")

    def test_pi_paths_are_resolved_as_pi_resolves_them(self):
        self.provider("pi")
        with patch.dict(os.environ, {"HOME": "/nonexistent-home"}):
            _, event = self.pi("write", {"path": "~/notes.md", "content": "x"})
        self.assertEqual(event["approval"]["code"], "flagged-boundary")
        _, event = self.pi("write", {"path": "@notes.md", "content": "x"})
        self.assertEqual(event["approval"]["code"], "granted")
        paths = protocol.active_assignment(self.crew)["paths"]
        self.assertIn("notes.md", paths)
        self.assertFalse({"~/notes.md", "@notes.md"} & set(paths))
        call = events.native_call("pi", "edit", {"path": "@src/a\u202fb.py"})
        self.assertEqual(call[1], ["src/a b.py"])
        _, event = self.pi("write", {"path": "file://elsewhere/x.py", "content": "x"})
        self.assertEqual(event["approval"]["code"], "flagged-boundary")

    def test_pi_powershell_is_judged_as_a_shell(self):
        self.provider("pi")
        output, event = self.pi("powershell", {"command": "git push"})
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(event["approval"]["code"], "flagged-outward")

    def test_created_file_trust_survives_device_renumbering_but_not_inode_changes(self):
        path = self.project / "new.py"
        path.write_text("x\n")
        status = path.stat()
        stamp = [status.st_dev + 1, status.st_ino]
        assignment = {"created": {str(path): stamp}}
        self.assertEqual(events.trusted_created(assignment), (str(path),))
        stamp[1] += 1
        self.assertEqual(events.trusted_created(assignment), ())

    def test_a_creation_counts_only_once_its_call_ran_and_the_file_is_unchanged(self):
        self.provider("claude")
        (self.project / "src").mkdir()
        new = self.project / "src" / "new.py"

        def claude(hook, call, inputs=None):
            tool = "Bash" if inputs else "Write"
            inputs = inputs or {"file_path": "src/new.py", "content": "x"}
            event = {"hook_event_name": hook, "session_id": "s", "tool_use_id": call}
            return self.send(
                {**event, "cwd": str(self.project), "tool_name": tool, "tool_input": inputs}
            )

        def created():
            return events.trusted_created(protocol.active_assignment(self.crew))

        claude("PreToolUse", "t1")
        new.write_text("the user's\n")  # the Write failed; someone else made the file
        claude("PostToolUseFailure", "t1")
        self.assertEqual(created(), ())
        _, event = claude("PreToolUse", "t2", {"command": "rm src/new.py"})
        self.assertEqual(event["approval"]["code"], "flagged-loss")
        new.unlink()
        claude("PreToolUse", "t3")
        new.write_text("x\n")
        claude("PostToolUse", "t3")
        self.assertEqual(created(), (str(new),))
        # Replaced under the same name, it is no longer the file this assignment made.
        (self.project / "src" / "tmp").write_text("replaced\n")
        os.replace(self.project / "src" / "tmp", new)
        self.assertEqual(created(), ())
        _, event = claude("PreToolUse", "t4", {"command": "rm src/new.py"})
        self.assertEqual(event["approval"]["code"], "flagged-loss")
        # Codex has no post-tool hook: its next event settles, and a missing file is dropped.
        self.provider("codex")
        add = {"command": "*** Begin Patch\n*** Add File: src/lazy.py\n+x\n*** End Patch\n"}
        self.codex("PreToolUse", "apply_patch", add)
        self.send({"hook_event_name": "Stop", "session_id": "s"})
        self.assertEqual(protocol.active_assignment(self.crew)["creating"], [])
        self.codex("PreToolUse", "apply_patch", add)
        (self.project / "src" / "lazy.py").write_text("x\n")
        self.send({"hook_event_name": "Stop", "session_id": "s"})
        self.assertEqual(created(), (str(self.project / "src" / "lazy.py"),))

    def test_provider_gating_and_creation_settlement_stay_independent(self) -> None:
        for provider, gated, settles_next in (
            ("claude", True, False),
            ("codex", True, True),
            ("pi", True, True),
            ("grok", False, False),
            ("unknown", False, False),
            (None, False, False),
            ("missing", True, False),
        ):
            with self.subTest(provider=provider):
                self.provider(provider)
                if provider == "missing":
                    self.crew.record.pop("provider")
                    store.write_json(self.current.meta_path, self.current.meta)
                path = self.project / f"{provider}.py"
                assignment = protocol.active_assignment(self.crew)
                events.note_creating(
                    self.current.directory, assignment["id"], str(path), [str(path)]
                )
                path.write_text("created\n")
                _, logged = self.send(
                    {
                        "hook_event_name": "PreToolUse",
                        "tool_name": "bash" if provider == "pi" else "Bash",
                        "tool_input": {"command": "git push"},
                        "tool_use_id": "next",
                        "cwd": str(self.project),
                    }
                )
                self.assertEqual("approval" in logged, gated)
                if gated:
                    self.assertEqual(logged["approval"]["code"], "flagged-outward")
                self.assertEqual(
                    str(path) in events.trusted_created(protocol.active_assignment(self.crew)),
                    settles_next,
                )
                self.send({"hook_event_name": "PostToolUse", "tool_use_id": str(path)})
                self.assertEqual(
                    str(path) in events.trusted_created(protocol.active_assignment(self.crew)),
                    gated,
                )

    def test_an_edit_only_writer_builds_and_tests_with_no_prompt(self):
        captain = shlex.join([sys.executable, "-P", "-m", "captain_barbossa", "memory", "add"])
        (self.project / "Makefile").write_text("test:\n\t@echo ok\n")
        for command in (
            "make test",
            "uv run pytest -q",
            "python3 -m unittest discover -s tests",
            "npm test",
            "npm run build",
            "cargo build",
            "go vet ./...",
            "ruff format src",
            f"{captain} Jack note done",
        ):
            with self.subTest(command=command):
                output, _ = self.codex("PermissionRequest", "Bash", {"command": command})
                self.assertEqual(output["hookSpecificOutput"]["decision"], {"behavior": "allow"})
        output, _ = self.codex("PermissionRequest", "Bash", {"command": "ruff format"})
        self.assertEqual(output["hookSpecificOutput"]["decision"]["behavior"], "deny")


if __name__ == "__main__":
    unittest.main()
