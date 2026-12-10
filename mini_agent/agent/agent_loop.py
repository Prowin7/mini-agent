"""Runs one task: explore and plan (read-only), edit, run the tests, repair a bounded number of times.

The model proposes; this module decides what runs. Test results come from real command output,
never from the model's own words.
"""

from dataclasses import replace
from pathlib import Path

from mini_agent.repo.command_runner import CommandNotAllowed, CommandRunner
from mini_agent.agent.helper_agent import ASK_HELPER_SPEC, run_helper
from mini_agent.agent.context import SUMMARY_REQUEST, clear_old_tool_results, estimate_tokens
from mini_agent.agent.llm_client import GeminiClient, LLMError, assistant_message
from mini_agent.knowledge.memory import DEFAULT_MEMORY_DIR, RepoMemory, format_notes, memory_path
from mini_agent.models import Message, RunResult, ToolResult, ToolSpec
from mini_agent.output.reporter import build_report
from mini_agent.repo.repo_inspector import DETECTED, PICK_FROM_LIST, format_repo_context, inspect_repo
from mini_agent.output.run_log import DEFAULT_LOGS_DIR, RunLog
from mini_agent.knowledge.skills import format_skill_list, load_skills
from mini_agent.repo.tools import Tools, format_command_output, truncate_middle
from mini_agent.repo.verifier import NO_NEW_FAILURES, PASS, Verifier, compare, describe_comparison, describe_outcome
from mini_agent.repo.workspace import Workspace, WorkspaceError

SETUP = "setup"
PLAN = "plan"
BASELINE = "baseline"
EDIT = "edit"
REPAIR = "repair"
VERIFY = "verify"
FINISH = "finish"

# Final statuses.
DONE = "done"  # tests ran and passed
TESTS_FAILING = "tests_failing"  # repair attempts used up, new failures (or unreadable ones) remain
OLD_FAILURES_REMAIN = "old_failures_remain"  # repair attempts used up, only tests that failed before still fail
UNVERIFIED = "unverified"  # no test command could run
BUDGET_EXHAUSTED = "budget_exhausted"
REFUSED = "refused"
ERROR = "error"

# How one conversation phase ended (besides BUDGET_EXHAUSTED, REFUSED, ERROR).
PHASE_ENDED = "phase_ended"  # the model replied without tool calls
PLAN_SUBMITTED = "plan_submitted"

# What to do next, given in the message that replaces a history that got too big.
RESUME_INSTRUCTIONS = {
    PLAN: "Continue PHASE 1: EXPLORE AND PLAN (read-only), then call submit_plan once.",
    EDIT: (
        "Continue PHASE 2: EDIT with edit_file and write_file. "
        "When done, reply with a short summary and no tool calls."
    ),
    REPAIR: (
        "Continue fixing the failing tests; fix only failures related to the task. When done, or if nothing "
        "related is left, reply with a short summary (say which failures are unrelated) and no tool calls."
    ),
}

STOPPING_OUTCOMES = [BUDGET_EXHAUSTED, REFUSED, ERROR]
EDIT_TOOLS = ["edit_file", "write_file"]
MAX_COMMIT_TITLE_CHARS = 60

SYSTEM_PROMPT = """You are a careful coding agent working inside one git repository.
- Make the smallest change that does the task. Do not refactor unrelated code.
- Follow the repository's own instructions (README, AGENTS.md, CONTRIBUTING.md) when they apply.
- Use only the tools given. Paths are relative to the repository root.
- Read a file before editing it. Copy old_text exactly from read_file output, without the 'N | ' prefixes.
- Do not change or delete tests to make them pass unless the task asks for it.
- Never claim that tests pass unless you saw the passing output.
- Never read, print or write secrets."""

SUBMIT_PLAN_SPEC = ToolSpec(
    name="submit_plan",
    description="Finish the planning phase. Call it once, after reading the code involved.",
    parameters={
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "One or two sentences: what will change and why."},
            "steps": {"type": "array", "items": {"type": "string"}, "description": "Ordered edit steps."},
            "files_to_change": {"type": "array", "items": {"type": "string"}, "description": "Repo-relative paths."},
            "test_command": {"type": "string", "description": "Command that runs the tests, if asked for one."},
            "assumptions": {"type": "array", "items": {"type": "string"}, "description": "Assumptions you made."},
            "questions": {"type": "array", "items": {"type": "string"}, "description": "Questions for the user."},
        },
        "required": ["summary", "steps"],
    },
)


def run_agent(
    repo_path,
    task,
    config,
    interactive,
    client=None,
    ask=input,
    logs_dir=DEFAULT_LOGS_DIR,
    console=None,
    memory_dir=DEFAULT_MEMORY_DIR,
):
    """Set up the repo, run the loop, commit on the agent branch, write the report. Returns a RunResult.

    Raises WorkspaceError (dirty tree, branch exists, ...) or LLMError (Gemini SDK not installed)
    before anything in the repo changes.
    """
    workspace = Workspace(repo_path)
    snapshot = workspace.require_clean_tree()
    if client is None:
        client = GeminiClient(config)  # before the branch, so a missing SDK leaves no branch behind

    log = RunLog([config.api_key], logs_dir, console)
    client.on_retry = lambda message: log.info("model", message)
    try:
        log.info(SETUP, f"repo {workspace.root} on branch {snapshot.branch} at {snapshot.head_commit[:12]}")
        log.info(SETUP, f"task: {task}")
        branch = workspace.create_agent_branch(task)
        log.info(SETUP, f"working on new branch {branch}")

        context = inspect_repo(workspace, config.allowed_commands, config.max_output_chars)
        log.event(
            "context",
            SETUP,
            f"language={context.language}, files={len(context.files)}, test command={context.test_command}",
            body=context.test_command_reason,
            data={
                "language": context.language,
                "test_command": context.test_command,
                "command_choice": context.command_choice,
                "docs": list(context.docs),
            },
        )

        command_runner = CommandRunner(workspace.root, config.allowed_commands, config.command_timeout_seconds)
        skills, skill_problems = load_skills()
        for problem in skill_problems:
            log.info(SETUP, f"skill skipped: {problem}")
        log.info(SETUP, f"{len(skills)} skills available")
        memory_file = memory_path(workspace.root, memory_dir)
        memory = RepoMemory(memory_file, log.redact, config.max_notes_per_run, config.notes_kept)
        log.info(SETUP, f"{len(memory.notes())} notes from earlier runs ({memory.path})")
        tools = Tools(workspace, command_runner, config.max_output_chars, skills, memory)
        loop = AgentLoop(config, client, tools, command_runner, context, log, interactive, ask)
        result = loop.run(task)

        commit = workspace.commit_all(commit_message(task, result.status))
        branch_deleted = False
        if commit:
            log.info(FINISH, f"committed {commit[:12]} on {branch}")
        else:
            branch_deleted = delete_empty_branch(workspace, snapshot, log)
        result = replace(
            result,
            branch=branch,
            branch_deleted=branch_deleted,
            commit=commit,
            jsonl_log=str(log.jsonl_path),
            text_log=str(log.text_path),
            task=task,
            start_branch=snapshot.branch,
            start_commit=snapshot.head_commit,
        )
        return write_report(result, workspace, config, log)
    finally:
        log.close()


def delete_empty_branch(workspace, snapshot, log):
    """No files changed: remove the empty agent branch so the same task can run again."""
    try:
        deleted_branch = workspace.delete_empty_agent_branch(snapshot)
    except WorkspaceError as error:
        log.info(FINISH, f"no files changed; kept the agent branch ({error})")
        return False
    log.info(FINISH, f"no files changed; deleted empty branch {deleted_branch}, back on {snapshot.branch}")
    return True


def write_report(result, workspace, config, log):
    """Save the patch and the evidence-based report next to the log files (both redacted)."""
    base_path = log.jsonl_path.with_suffix("")
    diff_text = workspace.diff(result.start_commit)
    patch_path = ""
    if diff_text:
        patch_path = str(base_path.with_suffix(".patch"))
        Path(patch_path).write_text(log.redact(diff_text), encoding="utf-8")
    result = replace(result, patch_path=patch_path)

    changed_files = workspace.changed_files(result.start_commit)
    report = log.redact(build_report(result, changed_files, config.max_tool_calls, config.max_repair_attempts))
    report_path = base_path.parent / f"{base_path.name}-report.md"
    report_path.write_text(report, encoding="utf-8")
    log.event("report", FINISH, f"report saved to {report_path}", data={"changed_files": changed_files})
    return replace(result, report=report, report_path=str(report_path))


def commit_message(task, status):
    title = task.strip().splitlines()[0]
    if len(title) > MAX_COMMIT_TITLE_CHARS:
        title = title[:MAX_COMMIT_TITLE_CHARS].rstrip() + "..."
    return f"agent: {title}\n\nStatus: {status}\nMade by mini-agent. Review before merging."


class AgentLoop:
    def __init__(self, config, client, tools, command_runner, context, log, interactive, ask=input):
        self.config = config
        self.client = client
        self.tools = tools
        self.command_runner = command_runner
        self.context = context
        self.log = log
        self.interactive = interactive
        self.ask = ask

        self.messages = []
        self.tool_calls_used = 0
        self.edit_count = 0  # successful edit_file / write_file calls
        self.plan = {}
        self.plan_call = None
        self.test_command = None
        self.test_command_note = ""
        self.verifier = Verifier(command_runner, log)
        self.baseline = None
        self.comparison = None
        self.test_runs = []
        self.repair_attempts = 0
        self.questions_and_answers = []
        self.model_summary = ""
        self.error = ""
        self.task = ""
        self.answers_text = ""
        self.edited_files = []
        self.loaded_skills = []
        self.helper_questions = 0
        self.cleared_results_logged = 0  # how many cleared results the log has reported so far
        self.last_input_tokens = 0
        self.summaries_done = 0

    def run(self, task):
        self.task = task
        self.messages.append(Message(role="user", text=self.first_message(task)))
        outcome = self.converse(PLAN)
        if outcome in STOPPING_OUTCOMES:
            return self.finish(outcome)
        if outcome == PHASE_ENDED:
            # The model answered in text instead of calling submit_plan; keep its text as the plan.
            self.plan = read_plan({"summary": self.model_summary})
        self.log.event("plan", PLAN, self.plan["summary"][:200], body=format_plan(self.plan), data={"plan": self.plan})

        self.answers_text = self.handle_questions()
        self.choose_test_command()
        if self.test_command:
            self.baseline = self.verifier.run(self.test_command, BASELINE)  # before any edit
        edit_text = self.edit_instructions(self.answers_text)
        if self.plan_call is not None:
            self.messages.append(tool_message(self.plan_call, edit_text, is_error=False))
        else:
            self.messages.append(Message(role="user", text=edit_text))

        outcome = self.converse(EDIT)
        return self.verify_and_repair(outcome)

    def verify_and_repair(self, outcome):
        while True:
            if outcome in (REFUSED, ERROR):
                return self.finish(outcome)
            if self.test_command is None:
                if outcome == BUDGET_EXHAUSTED:
                    return self.finish(BUDGET_EXHAUSTED)
                return self.finish(UNVERIFIED)

            after = self.verifier.run(self.test_command, VERIFY)
            self.test_runs.append(after.command_result)
            self.comparison = compare(self.baseline, after)
            self.log.event("compare", VERIFY, describe_comparison(self.comparison), data={"status": self.comparison.status})

            if outcome == BUDGET_EXHAUSTED:
                return self.finish(BUDGET_EXHAUSTED)  # tests still ran, so the report has real evidence
            if self.comparison.status == PASS:
                return self.finish(DONE)
            # Any failure left gets a repair, old ones too: a test that still fails means the fix didn't work.
            if self.repair_attempts >= self.config.max_repair_attempts:
                return self.finish(self.failing_status())

            self.repair_attempts += 1
            self.messages.append(Message(role="user", text=self.repair_message(after)))
            edits_before = self.edit_count
            outcome = self.converse(REPAIR)
            if outcome == PHASE_ENDED and self.edit_count == edits_before:
                # The model chose not to edit (e.g. the failures are unrelated); rerunning would give the same result.
                self.log.info(REPAIR, "no edits in this repair round; stopping repairs")
                return self.finish(self.failing_status())

    def failing_status(self):
        if self.comparison.status == NO_NEW_FAILURES:
            return OLD_FAILURES_REMAIN
        return TESTS_FAILING

    def converse(self, phase):
        """Talk to the model until it stops calling tools, submits a plan, or a limit is hit."""
        plan_phase = phase == PLAN
        specs = self.tools.specs(plan_phase)
        if self.config.helper_max_questions > 0:
            specs.append(ASK_HELPER_SPEC)  # stays offered after the limit, so the tool list never changes mid-run
        if plan_phase:
            specs.append(SUBMIT_PLAN_SPEC)

        while True:
            if self.history_too_big():
                summary_outcome = self.summarize_history(phase, specs)
                if summary_outcome is not None:
                    return summary_outcome
            try:
                messages_to_send = clear_old_tool_results(self.messages, self.config.keep_recent_tool_results)
                self.log_cleared_results(phase, messages_to_send)
                response = self.client.chat(SYSTEM_PROMPT, messages_to_send, specs)
            except LLMError as error:
                self.error = str(error)
                self.log.event("error", phase, f"model call failed: {error}")
                return ERROR
            self.log.model_reply(phase, response)
            self.last_input_tokens = response.input_tokens
            self.messages.append(assistant_message(response))

            if response.stop_reason == "refusal":
                self.error = "The model refused to continue."
                return REFUSED
            if not response.tool_calls:
                self.model_summary = response.text
                if response.stop_reason == "max_tokens":
                    self.log.info(phase, "model reply was cut off at its output token limit")
                return PHASE_ENDED

            plan_call = None
            for call in response.tool_calls:
                if plan_phase and call.name == SUBMIT_PLAN_SPEC.name:
                    if plan_call is None:
                        plan_call = call  # answered later, together with the edit instructions
                    else:
                        self.messages.append(tool_message(call, "Ignored: plan already submitted.", is_error=True))
                    continue
                if self.tool_calls_used >= self.config.max_tool_calls:
                    self.error = f"Tool call budget of {self.config.max_tool_calls} used up."
                    self.log.event("budget", phase, self.error)
                    return BUDGET_EXHAUSTED
                self.tool_calls_used += 1
                if call.name == ASK_HELPER_SPEC.name:
                    result = self.ask_helper(call.arguments)
                else:
                    result = self.tools.execute(call.name, call.arguments, plan_phase)
                if result.ok and call.name in EDIT_TOOLS:
                    self.edit_count += 1
                    if call.arguments["path"] not in self.edited_files:
                        self.edited_files.append(call.arguments["path"])
                if result.ok and call.name == "load_skill" and call.arguments["name"] not in self.loaded_skills:
                    self.loaded_skills.append(call.arguments["name"])
                self.log.tool_call(phase, call, result)
                self.messages.append(tool_message(call, result.output, is_error=not result.ok))

            if plan_call is not None:
                self.plan_call = plan_call
                self.plan = read_plan(plan_call.arguments)
                return PLAN_SUBMITTED

    def ask_helper(self, arguments):
        """One read-only helper question; costs one main tool call. Problems go back to the model as errors."""
        question = None
        if isinstance(arguments, dict):
            question = arguments.get("question")
        if not isinstance(question, str) or not question.strip():
            return ToolResult(ok=False, output="Error: ask_helper needs a non-empty 'question' string.")
        if self.helper_questions >= self.config.helper_max_questions:
            limit = self.config.helper_max_questions
            message = f"Error: helper limit reached ({limit} per run). Read the files yourself."
            return ToolResult(ok=False, output=message)
        self.helper_questions += 1
        repo_context_text = format_repo_context(self.context, self.config.max_output_chars)
        return run_helper(self.client, self.tools, question.strip(), repo_context_text, self.config, self.log)

    def log_cleared_results(self, phase, messages_to_send):
        """Log when more old tool results are cleared than last time, so the log shows the clearing."""
        cleared_count = 0
        for original, sent in zip(self.messages, messages_to_send):
            if sent.text != original.text:
                cleared_count += 1
        if cleared_count > self.cleared_results_logged:
            self.log.info(phase, f"{cleared_count} old tool results cleared from what the model sees")
            self.cleared_results_logged = cleared_count

    # --- summarizing a history that got too big ---

    def history_too_big(self):
        if self.summaries_done >= self.config.max_summaries:
            return False
        tokens = self.last_input_tokens
        if tokens == 0:
            tokens = estimate_tokens(self.messages)  # no count from the provider, or the history was just replaced
        return tokens > self.config.summarize_at_input_tokens

    def summarize_history(self, phase, specs):
        """Replace the whole history with one message built around the model's summary. Returns ERROR or None.

        Replaced whole, because cutting it partway could split a tool call from its result.
        """
        request = clear_old_tool_results(self.messages, self.config.keep_recent_tool_results)
        request.append(Message(role="user", text=SUMMARY_REQUEST))
        try:
            # Same tools as before, so the provider accepts the tool calls already in the history.
            response = self.client.chat(SYSTEM_PROMPT, request, specs)
        except LLMError as error:
            self.error = str(error)
            self.log.event("error", phase, f"model call for the summary failed: {error}")
            return ERROR
        self.log.model_reply(phase, response)

        self.summaries_done += 1
        resume_text = self.resume_text(phase, response.text.strip())
        summary_count = f"{self.summaries_done} of {self.config.max_summaries}"
        self.log.event("summary", phase, f"history replaced by summary {summary_count}", body=resume_text)
        self.messages = [Message(role="user", text=resume_text)]
        self.last_input_tokens = 0
        self.cleared_results_logged = 0
        return None

    def resume_text(self, phase, model_summary):
        """Task, repo, the model's summary, facts the agent checked itself, and what to do next."""
        lines = [
            f"Task: {self.task}",
            "",
            format_repo_context(self.context, self.config.max_output_chars),
            "",
            self.skill_list_text(),
            self.notes_text(),
            "The earlier conversation was replaced by this summary to save space.",
            "Earlier file contents are gone: read a file again before editing it.",
            "",
            "Your own summary of the work so far (not checked by the agent):",
            model_summary or "(none written)",
            "",
            "Facts recorded by the agent:",
        ]
        if self.plan.get("summary"):
            lines.append(f"- Plan: {self.plan['summary']} Steps: {'; '.join(self.plan['steps'])}")
        if self.answers_text:
            lines.append(self.answers_text)
        lines.append(f"- Files edited so far: {', '.join(self.edited_files) or 'none'}")
        if self.loaded_skills:
            lines.append(f"- Skills you loaded (load again if you still need them): {', '.join(self.loaded_skills)}")
        if self.baseline is not None:
            lines.append(f"- Tests before any edit ({self.test_command}): {describe_outcome(self.baseline)}")
        if self.comparison is not None:
            lines.append(f"- Last test run, compared with before: {describe_comparison(self.comparison)}")
        if self.helper_questions:
            lines.append(f"- Helper questions used: {self.helper_questions} of {self.config.helper_max_questions}.")
        if self.repair_attempts:
            lines.append(f"- Repair attempt {self.repair_attempts} of {self.config.max_repair_attempts}.")
        lines.append("")
        lines.append(RESUME_INSTRUCTIONS[phase])
        if phase == PLAN:
            lines.append(self.test_command_hint())
            lines.append(self.questions_hint())
        lines.append(f"Tool calls left: {self.tool_calls_left()}.")
        return "\n".join(lines)

    # --- plan follow-up ---

    def handle_questions(self):
        """Ask the user the model's questions. Returns text for the model, or "" if there were none."""
        questions = self.plan["questions"]
        if not questions:
            return ""

        if not self.interactive:
            for question in questions:
                self.questions_and_answers.append((question, ""))
            self.log.event("question", PLAN, "non-interactive: questions not asked", body="\n".join(questions))
            return (
                "Nobody can answer your questions in this run. Pick the most reasonable reading "
                "and list it as an assumption in your final summary."
            )

        answer_lines = ["Answers from the user:"]
        for question in questions:
            answer = self.ask_user(f"\nThe agent asks: {question}\nYour answer (Enter to let the agent decide): ")
            self.questions_and_answers.append((question, answer))
            self.log.event("question", PLAN, question, body=f"answer: {answer or '(none)'}")
            answer_lines.append(f"Q: {question}")
            if answer:
                answer_lines.append(f"A: {answer}")
            else:
                answer_lines.append("A: (no answer; decide yourself and state it as an assumption)")
        return "\n".join(answer_lines)

    def choose_test_command(self):
        """Settle the test command before editing. Commands outside the allowlist need the user's yes."""
        if self.context.command_choice == DETECTED:
            self.test_command = self.context.test_command
            self.test_command_note = self.context.test_command_reason
        else:
            self.pick_proposed_command(self.plan["test_command"])
        self.log.event(
            "test_command",
            PLAN,
            f"{self.test_command}",
            body=self.test_command_note,
            data={"test_command": self.test_command, "proposed": self.plan["test_command"]},
        )

    def pick_proposed_command(self, proposed):
        if not proposed:
            self.test_command_note = "No test command was detected and the model proposed none."
            return
        try:
            allowed = self.command_runner.is_allowed(proposed)
        except CommandNotAllowed as error:
            self.test_command_note = f"The model proposed an unusable command: {error}"
            return
        if allowed:
            self.test_command = proposed
            self.test_command_note = "Picked by the model from the allowed list."
            return
        if not self.interactive:
            self.test_command_note = (
                f"The model suggested '{proposed}', which is not on the allowed list. "
                "Not run: non-interactive mode cannot ask for approval."
            )
            return

        answer = self.ask_user(
            f"\nThe model wants to run '{proposed}' to test the change. It is not on the allowed list.\n"
            "Allow it for this run? [y/N] "
        )
        if answer.lower() in ("y", "yes"):
            self.command_runner.add_confirmed_command(proposed)
            self.test_command = proposed
            self.test_command_note = "Suggested by the model and approved by the user."
        else:
            self.test_command_note = f"The user did not approve '{proposed}'."

    def ask_user(self, prompt):
        try:
            return self.ask(prompt).strip()
        except EOFError:
            return ""  # no terminal input available

    # --- messages to the model ---

    def first_message(self, task):
        lines = [
            f"Task: {task}",
            "",
            format_repo_context(self.context, self.config.max_output_chars),
            "",
            self.skill_list_text(),
            self.notes_text(),
            "PHASE 1: EXPLORE AND PLAN (read-only).",
            "Use list_files, search and read_file to find the code involved. Do not guess file contents.",
            "When you understand the change, call submit_plan once.",
            self.test_command_hint(),
            self.questions_hint(),
            f"Tool call budget for the whole run: {self.config.max_tool_calls}.",
        ]
        return "\n".join(lines)

    def skill_list_text(self):
        """The skill list plus a blank line, or "" when there are no skills."""
        text = format_skill_list(list(self.tools.skills.values()))
        if text:
            return text + "\n"
        return ""

    def notes_text(self):
        """Saved repo notes plus a blank line, or "" when memory is off or empty."""
        if self.tools.memory is None:
            return ""
        text = format_notes(self.tools.memory.notes())
        if text:
            return text + "\n"
        return ""

    def test_command_hint(self):
        if self.context.command_choice == DETECTED:
            return f"Tests: the agent runs '{self.context.test_command}' after your edits. Leave test_command empty."
        if self.context.command_choice == PICK_FROM_LIST:
            allowed = ", ".join(self.config.allowed_commands)
            return f"Tests: put the command that runs this repo's tests in test_command, chosen from: {allowed}."
        return (
            "Tests: none of the allowed commands fit this repo. Put the command that runs its tests in "
            "test_command; the user must approve it before it runs. Leave it empty if the repo has no tests."
        )

    def questions_hint(self):
        if self.interactive:
            return (
                "If the task is unclear in a way the code cannot answer, put short questions in questions; "
                "the user answers them before you edit."
            )
        return "Nobody can answer questions in this run. Do not ask; write every assumption in assumptions."

    def edit_instructions(self, answers_text):
        lines = ["Plan recorded."]
        if answers_text:
            lines.append(answers_text)
        lines.append("")
        lines.append("PHASE 2: EDIT.")
        lines.append("Make the planned changes with edit_file (existing files) and write_file (new files).")
        if self.baseline is not None:
            lines.append(f"Tests before your edits ({self.test_command}): {describe_outcome(self.baseline)}.")
        if self.test_command:
            lines.append(
                f"You may run '{self.test_command}' with run_command to check your work. "
                "The agent runs it again after you finish."
            )
        else:
            lines.append("No test command will run, so re-read your edits carefully.")
        if self.tools.memory is not None:
            lines.append(
                f"You may save up to {self.config.max_notes_per_run} short notes with save_note that would help "
                "a future run on this repo (how tests run, a quirk of the code). Skip it if nothing is worth keeping."
            )
        lines.append("When you are done, reply with a short summary of what you changed and no tool calls.")
        lines.append(f"Tool calls left: {self.tool_calls_left()}.")
        return "\n".join(lines)

    def repair_message(self, after):
        output = truncate_middle(format_command_output(after.command_result), self.config.max_output_chars)[0]
        lines = [
            f"Tests still fail (repair attempt {self.repair_attempts} of {self.config.max_repair_attempts}).",
            f"Compared with before your edits: {describe_comparison(self.comparison)}.",
            "",
            output,
            "",
            "Find the cause and fix it with the edit tools. Do not weaken or delete tests unless the task asks for it.",
        ]
        if self.comparison.still_failing:
            lines.append(
                f"These tests failed before your edits too: {', '.join(self.comparison.still_failing)}. "
                "Fix them only if they are related to the task. If they are unrelated, make no edits for them."
            )
            lines.append(
                "If nothing you should fix is left, make no edits at all: reply without tool calls, "
                "say which failures are unrelated to the task and why. The agent then stops repairing."
            )
        lines.append("When done, reply with a short summary and no tool calls.")
        lines.append(f"Tool calls left: {self.tool_calls_left()}.")
        return "\n".join(lines)

    def tool_calls_left(self):
        return max(0, self.config.max_tool_calls - self.tool_calls_used)

    def finish(self, status):
        self.log.event(
            "finish",
            FINISH,
            f"status={status}, tool calls={self.tool_calls_used}, repairs={self.repair_attempts}, "
            f"test runs={len(self.test_runs)}",
            body=self.error,
        )
        return RunResult(
            status=status,
            plan=self.plan,
            test_command=self.test_command,
            test_command_note=self.test_command_note,
            test_runs=tuple(self.test_runs),
            repair_attempts=self.repair_attempts,
            tool_calls_used=self.tool_calls_used,
            questions_and_answers=tuple(self.questions_and_answers),
            model_summary=self.model_summary,
            error=self.error,
            baseline=self.baseline,
            comparison=self.comparison,
        )


def tool_message(call, text, is_error):
    return Message(role="tool", text=text, tool_call_id=call.id, tool_name=call.name, is_error=is_error)


def text_value(value):
    if isinstance(value, str):
        return value.strip()
    return ""


def string_list(value):
    """Keep the non-empty strings of a list the model sent; anything else becomes an empty list."""
    items = []
    if not isinstance(value, list):
        return items
    for item in value:
        if isinstance(item, str) and item.strip():
            items.append(item.strip())
    return items


def read_plan(arguments):
    """Normalise submit_plan arguments; the model may leave out or mistype any field."""
    if not isinstance(arguments, dict):
        arguments = {}
    return {
        "summary": text_value(arguments.get("summary")),
        "steps": string_list(arguments.get("steps")),
        "files_to_change": string_list(arguments.get("files_to_change")),
        "test_command": text_value(arguments.get("test_command")),
        "assumptions": string_list(arguments.get("assumptions")),
        "questions": string_list(arguments.get("questions")),
    }


def format_plan(plan):
    lines = [plan["summary"]]
    for title, key in [("Steps", "steps"), ("Files", "files_to_change"), ("Assumptions", "assumptions"), ("Questions", "questions")]:
        if plan[key]:
            lines.append(f"{title}:")
            for item in plan[key]:
                lines.append(f"  - {item}")
    return "\n".join(lines)
