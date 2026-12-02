import shlex
import tempfile
import unittest
from pathlib import Path

from captain_barbossa import cli
from captain_barbossa.native import approval
from captain_barbossa.native import instructions as instruction_prompts


class InstructionSizeTests(unittest.TestCase):
    """Regression tests for the generated instruction sizes (instruction_prompts.agent_instructions)."""

    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_crew_instructions_are_much_shorter_than_the_captains(self):
        crew_text = instruction_prompts.agent_instructions(
            self.directory, "crew member Jack", "codex"
        )
        captain_text = instruction_prompts.agent_instructions(
            self.directory, "Captain Barbossa", "pi"
        )
        crew_words = len(crew_text.split())
        captain_words = len(captain_text.split())
        self.assertLess(crew_words, captain_words)
        # Guards against the crew memory block creeping back toward the captain's.
        self.assertLessEqual(crew_words, 350)
        prefix_size = len(instruction_prompts.captain_command(self.directory.name))
        self.assertLessEqual(len(crew_text) - prefix_size, 2320)
        self.assertLessEqual(len(captain_text) - prefix_size, 10400)

    def test_verification_guidance_is_role_scoped(self):
        crew = instruction_prompts.agent_instructions(self.directory, "crew member Jack")
        captain = instruction_prompts.agent_instructions(self.directory, "Captain Barbossa")
        self.assertIn("Done runs the verify target first; use a 10-minute command timeout.", crew)
        self.assertIn("[--verify TARGET]", captain)
        self.assertNotIn("[--verify TARGET]", crew)

    def test_operation_routing_is_direct_and_authorization_scoped(self):
        text = instruction_prompts.agent_instructions(self.directory, "Captain Barbossa")
        self.assertIn("run CAPTAIN do VERB yourself in one step", text)
        self.assertIn("require an explicit user request", text)
        self.assertIn("a request authorizes only its stated scope", text)
        self.assertNotIn("do resolve --intent", text)
        self.assertNotIn("Judge a target by its recipe", text)
        self.assertNotIn("CAPTAIN do run build|", text)

    def test_only_the_captain_learns_to_retier_a_running_crew(self):
        captain = " ".join(
            instruction_prompts.agent_instructions(self.directory, "Captain Barbossa").split()
        )
        self.assertIn("CAPTAIN model 'NAME' cheap|mid|strong|<model>", captain)
        self.assertIn(
            "a cheap crew that is stuck, looping, or out of its depth -> step up; "
            "a mechanical follow-up on a strong crew -> step down",
            captain,
        )
        crew = instruction_prompts.agent_instructions(self.directory, "crew member Jack")
        self.assertNotIn("CAPTAIN model", crew)

    def test_routine_work_is_pinned_to_cheap_and_never_steps_up_on_a_hunch(self):
        captain = " ".join(
            instruction_prompts.agent_instructions(self.directory, "Captain Barbossa").split()
        )
        cheap_sentence = captain.split("cheap for simple work")[1].split("mid for a")[0]
        self.assertIn("still needs watching", cheap_sentence)
        # The tier table named each of these in turn, telling the captain how to pick a model
        # for work that needs no crew at all: the first four belong to CAPTAIN do, the rest to
        # a quiet --write turn that costs no pane.
        for elsewhere in (
            "commits",
            "tests",
            "lint",
            "formatting",
            "docs",
            "chores",
            "renames",
            "mechanical",
        ):
            self.assertNotIn(elsewhere, cheap_sentence)
        self.assertIn("Never step up just because a task feels risky or important.", captain)
        # The old wording made ambiguity a reason to spend more, which drifted every task up.
        self.assertNotIn("Step up a tier when the task is ambiguous", captain)
        self.assertNotIn("step up only when the user asks for a stronger model", captain)

    def test_both_roles_preserve_existing_files_and_ask_before_replacing_content(self):
        rule = (
            "Never overwrite, rewrite from scratch, or discard existing files or "
            "unsaved/uncommitted work (yours or anyone else's). Edit in place; preserve "
            "existing content. If an assignment implies replacing existing content, "
            "stop and ask the user first; never decide alone."
        )
        for role in ("Captain Barbossa", "crew member Jack"):
            with self.subTest(role=role):
                instructions = " ".join(
                    instruction_prompts.agent_instructions(self.directory, role).split()
                )
                self.assertIn(rule, instructions)
                captain_rule = "The captain must also ask the user first, never instruct crew to override files."
                self.assertEqual(captain_rule in instructions, role == "Captain Barbossa")

    def test_crew_only_gets_the_repo_memory_read_for_every_provider(self):
        for provider in (None, "codex", "claude", "pi"):
            with self.subTest(provider=provider):
                crew = instruction_prompts.agent_instructions(
                    self.directory, "crew member Jack", provider
                )
                self.assertEqual(
                    len(
                        [
                            line
                            for line in crew.splitlines()
                            if line.startswith("  ") and " memory " in line
                        ]
                    ),
                    1,
                )
                self.assertNotIn(" memory add ", crew)
                self.assertIn("memory show --scope repo", crew)
                for phrase in (
                    "Do not create Herdr panes/tabs",
                    "Only the captain manages crew",
                    "Read project/session memory",
                    "context compaction",
                    "Crew recruiting ruleset",
                    "Any task request",
                    "captain_wait",
                    "--model",
                ):
                    self.assertNotIn(phrase, crew)

    def test_crew_protocol_commands_use_own_name_and_session_prefix(self):
        for provider, protocol in (("codex", False), ("claude", False), ("pi", True)):
            for name in ("Jack", "Gibbs"):
                with self.subTest(provider=provider, protocol=protocol, name=name):
                    text = instruction_prompts.agent_instructions(
                        self.directory, f"crew member {name}", provider, protocol=protocol
                    )
                    prefix, *commands = [
                        line.strip() for line in text.splitlines() if line.startswith("  ")
                    ]
                    self.assertEqual(
                        prefix, instruction_prompts.captain_command(self.directory.name)
                    )
                    self.assertEqual(text.count(prefix), 1)
                    self.assertEqual(len(commands), 4)
                    inbox = "Read mail at turn start: "
                    if provider == "codex":
                        commands.append(
                            next(
                                line.removeprefix(inbox)
                                for line in text.splitlines()
                                if line.startswith(inbox)
                            )
                        )
                    else:
                        self.assertNotIn("CAPTAIN inbox", text)
                    for example in commands:
                        self.assertTrue(example.startswith("CAPTAIN "))
                        expanded = prefix + example.removeprefix("CAPTAIN")
                        command = shlex.split(expanded)
                        args = cli.parser().parse_args(
                            ["read" if arg == "ACTION" else arg for arg in command[3:]]
                        )
                        self.assertEqual(args.session, self.directory.name)
                        if args.command in ("check", "ask", "done", "inbox"):
                            self.assertEqual(command[6], name)
                        if args.command in ("check", "ask", "done"):
                            self.assertIsNone(args.assignment)
                        cwd = str(self.directory.resolve())
                        request = approval.Request(
                            tool="Bash", project=cwd, cwd=cwd, command=expanded
                        )
                        self.assertEqual(approval.decide(request).code, "granted")
                    self.assertIn("launch-bound CAPTAIN_ASSIGNMENT", text)
                    self.assertNotIn("NAME", text)
                    self.assertIn(
                        "Check filesystem/work actions only; protocol commands validate "
                        "themselves without check:",
                        text,
                    )
                    self.assertIn(f"Identity: {name}; ask reaches captain.", text)

    def test_captain_instructions_keep_the_full_memory_ruleset(self):
        captain_text = instruction_prompts.agent_instructions(self.directory, "Captain Barbossa")
        self.assertIn("Do not store secrets", captain_text)
        self.assertIn("Commit and PR attribution", captain_text)

    def test_captain_memory_block_stays_within_its_word_budget(self):
        # It rides in every captain session; a new rule must buy its words from old ones.
        self.assertLessEqual(len(instruction_prompts.CAPTAIN_MEMORY.split()), 250)

    def test_a_quiet_wait_result_is_rearmed_without_spending_a_captain_turn(self):
        """Quiet results must not need a model turn to rearm."""
        text = instruction_prompts.agent_instructions(self.directory, "Captain Barbossa", "pi")
        block = text.split("All unresolved assignments")[1].split(" For more detail")[0]
        self.assertIn("quiet renewals cost no model turn", block)
        self.assertIn("The bridge acknowledges only received deliveries", block)
        # The old rule made every delivery, timeout included, a full working turn.
        self.assertNotIn("Rearm after a timeout if work remains", block)
        # Token-budgeted: rewording the rule must not buy itself more lines.
        self.assertLessEqual(len(block.splitlines()), 7)

    def test_captain_routes_unread_file_questions_to_background_crew(self):
        captain = " ".join(
            instruction_prompts.agent_instructions(self.directory, "Captain Barbossa").split()
        )
        self.assertIn(
            "Read-only work needing judgment (research, review, triage, unread code): background crew",
            captain,
        )
        self.assertIn(
            "Answer from what you have already read. Use CAPTAIN inspect --help for bounded reads.",
            captain,
        )
        self.assertNotIn("CAPTAIN inspect files|", captain)

    def test_a_quiet_turn_that_reports_no_answer_is_relayed_not_replaced(self):
        """A live captain read a refusal and presented a confident answer of its own."""
        captain = " ".join(
            instruction_prompts.agent_instructions(self.directory, "Captain Barbossa").split()
        )
        self.assertIn(
            "If the turn reports no answer, relay its own words; never present an answer "
            "of your own in their place.",
            captain,
        )

    def test_captain_uses_one_routing_checklist(self):
        captain = " ".join(
            instruction_prompts.agent_instructions(self.directory, "Captain Barbossa").split()
        )
        self.assertEqual(captain.count("Route each task in this order:"), 1)
        self.assertIn(
            'Do the judgment work yourself only if the user says "yourself", "no crew", or '
            '"do not recruit".',
            captain,
        )
        crew = instruction_prompts.agent_instructions(self.directory, "crew member Jack")
        self.assertNotIn("Route each task in this order:", crew)

    def test_background_wait_announces_its_own_completion(self):
        captain = " ".join(
            instruction_prompts.agent_instructions(self.directory, "Captain Barbossa").split()
        )
        self.assertIn(
            "A background wait announces its own completion: never sleep, poll, or "
            "re-read its output file while waiting.",
            captain,
        )
        # The pi captain_wait block has its own rearm rules; it must stay untouched.
        pi_captain = " ".join(
            instruction_prompts.agent_instructions(self.directory, "Captain Barbossa", "pi").split()
        )
        self.assertNotIn("A background wait announces its own completion", pi_captain)
        crew = instruction_prompts.agent_instructions(self.directory, "crew member Jack")
        self.assertNotIn("A background wait announces its own completion", crew)

    def test_arming_a_wait_after_recruiting_is_required_not_advisory(self):
        captain = " ".join(
            instruction_prompts.agent_instructions(self.directory, "Captain Barbossa").split()
        )
        self.assertIn(
            "Arm a background wait right after recruiting to receive crew results.",
            captain,
        )
        self.assertNotIn("mail drain only runs inside a wait", captain)

    def test_a_dev_mode_captain_outruns_its_installed_crew_binary(self):
        captain = " ".join(
            instruction_prompts.agent_instructions(self.directory, "Captain Barbossa").split()
        )
        self.assertIn(
            "While a captain runs a checkout build newer than the installed CLI, its "
            "crew cannot read mail, since crew run the installed binary.",
            captain,
        )

    def test_memory_query_is_a_literal_search(self):
        text = instruction_prompts.agent_instructions(self.directory, "Captain Barbossa")
        query_line = next(line for line in text.splitlines() if "memory query" in line)
        self.assertIn("Literal search:", query_line)

    def test_crew_runs_its_own_commands_and_waits_for_the_mailed_answer(self):
        """A crew that prints an ask command as text and self-answers it is a live bug."""
        crew = instruction_prompts.agent_instructions(self.directory, "crew member Jack")
        self.assertIn("Run every command yourself; never print one for the captain to run.", crew)
        self.assertIn(
            "After ask, stop and wait for the answer as mail; never answer your own question.",
            crew,
        )


if __name__ == "__main__":
    unittest.main()
