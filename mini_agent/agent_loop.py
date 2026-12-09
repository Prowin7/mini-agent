"""Runs one task: explore and plan (read-only), edit, run the tests, repair a bounded number of times.

The model proposes; this module decides what runs. Test results come from real command output,
never from the model's own words.
"""

from dataclasses import asdict, replace

from mini_agent.command_runner import CommandNotAllowed, CommandRunner
from mini_agent.llm_client import LLMError, assistant_message, create_client
from mini_agent.models import CommandResult, Message, RunResult, ToolSpec
from mini_agent.repo_inspector import DETECTED, PICK_FROM_LIST, format_repo_context, inspect_repo
from mini_agent.run_log import DEFAULT_LOGS_DIR, RunLog, format_command_body
from mini_agent.tools import Tools, format_command_output, truncate_middle
from mini_agent.workspace import Workspace

SETUP = "setup"
PLAN = "plan"
EDIT = "edit"
REPAIR = "repair"
VERIFY = "verify"
FINISH = "finish"

# Final statuses.
DONE = "done"  # tests ran and passed
TESTS_FAILING = "tests_failing"  # repair attempts used up, tests still fail
UNVERIFIED = "unverified"  # no test command could run
BUDGET_EXHAUSTED = "budget_exhausted"
REFUSED = "refused"
ERROR = "error"

# How one conversation phase ended (besides BUDGET_EXHAUSTED, REFUSED, ERROR).
PHASE_ENDED = "phase_ended"  # the model replied without tool calls
PLAN_SUBMITTED = "plan_submitted"

STOPPING_OUTCOMES = [BUDGET_EXHAUSTED, REFUSED, ERROR]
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


def run_agent(repo_path, task, config, interactive, client=None, ask=input, logs_dir=DEFAULT_LOGS_DIR, console=None):
    """Set up the repo, run the loop, commit on the agent branch. Returns a RunResult.

    Raises WorkspaceError (dirty tree, branch exists, ...) or LLMError (provider not available)
    before anything in the repo changes.
    """
    workspace = Workspace(repo_path)
    snapshot = workspace.require_clean_tree()
    if client is None:
        client = create_client(config)  # before the branch, so a missing SDK leaves no branch behind

    log = RunLog([config.api_key], logs_dir, console)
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
        tools = Tools(workspace, command_runner, config.max_output_chars)
        loop = AgentLoop(config, client, tools, command_runner, context, log, interactive, ask)
        result = loop.run(task)

        commit = workspace.commit_all(commit_message(task, result.status))
        if commit:
            log.info(FINISH, f"committed {commit[:12]} on {branch}")
        else:
            log.info(FINISH, "no files changed; nothing committed")
        return replace(
            result,
            branch=branch,
            commit=commit,
            jsonl_log=str(log.jsonl_path),
            text_log=str(log.text_path),
        )
    finally:
        log.close()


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
        self.plan = {}
        self.plan_call = None
        self.test_command = None
        self.test_command_note = ""
        self.test_runs = []
        self.repair_attempts = 0
        self.questions_and_answers = []
        self.model_summary = ""
        self.error = ""

    def run(self, task):
        self.messages.append(Message(role="user", text=self.first_message(task)))
        outcome = self.converse(PLAN)
        if outcome in STOPPING_OUTCOMES:
            return self.finish(outcome)
        if outcome == PHASE_ENDED:
            # The model answered in text instead of calling submit_plan; keep its text as the plan.
            self.plan = read_plan({"summary": self.model_summary})
        self.log.event("plan", PLAN, self.plan["summary"][:200], body=format_plan(self.plan), data={"plan": self.plan})

        answers_text = self.handle_questions()
        self.choose_test_command()
        edit_text = self.edit_instructions(answers_text)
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

            result = self.run_tests()
            if outcome == BUDGET_EXHAUSTED:
                return self.finish(BUDGET_EXHAUSTED)  # tests still ran, so the report has real evidence
            if tests_passed(result):
                return self.finish(DONE)
            if self.repair_attempts >= self.config.max_repair_attempts:
                return self.finish(TESTS_FAILING)

            self.repair_attempts += 1
            self.messages.append(Message(role="user", text=self.repair_message(result)))
            outcome = self.converse(REPAIR)

    def converse(self, phase):
        """Talk to the model until it stops calling tools, submits a plan, or a limit is hit."""
        plan_phase = phase == PLAN
        specs = self.tools.specs(plan_phase)
        if plan_phase:
            specs.append(SUBMIT_PLAN_SPEC)

        while True:
            try:
                response = self.client.chat(SYSTEM_PROMPT, self.messages, specs)
            except LLMError as error:
                self.error = str(error)
                self.log.event("error", phase, f"model call failed: {error}")
                return ERROR
            self.log.model_reply(phase, response)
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
                result = self.tools.execute(call.name, call.arguments, plan_phase)
                self.log.tool_call(phase, call, result)
                self.messages.append(tool_message(call, result.output, is_error=not result.ok))

            if plan_call is not None:
                self.plan_call = plan_call
                self.plan = read_plan(plan_call.arguments)
                return PLAN_SUBMITTED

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

    # --- tests ---

    def run_tests(self):
        try:
            result = self.command_runner.run(self.test_command)
        except CommandNotAllowed as error:
            result = CommandResult(
                command=self.test_command,
                exit_code=None,
                stdout="",
                stderr="",
                duration_seconds=0.0,
                timed_out=False,
                error=str(error),
            )
        passed = tests_passed(result)
        if passed:
            summary = f"{self.test_command} -> passed"
        else:
            summary = f"{self.test_command} -> failed"
        command_data = asdict(result)
        self.log.event(
            "test",
            VERIFY,
            summary,
            body=format_command_body(command_data),
            data={"command": command_data, "passed": passed},
        )
        self.test_runs.append(result)
        return result

    # --- messages to the model ---

    def first_message(self, task):
        lines = [
            f"Task: {task}",
            "",
            format_repo_context(self.context, self.config.max_output_chars),
            "",
            "PHASE 1: EXPLORE AND PLAN (read-only).",
            "Use list_files, search and read_file to find the code involved. Do not guess file contents.",
            "When you understand the change, call submit_plan once.",
            self.test_command_hint(),
            self.questions_hint(),
            f"Tool call budget for the whole run: {self.config.max_tool_calls}.",
        ]
        return "\n".join(lines)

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
        if self.test_command:
            lines.append(
                f"You may run '{self.test_command}' with run_command to check your work. "
                "The agent runs it again after you finish."
            )
        else:
            lines.append("No test command will run, so re-read your edits carefully.")
        lines.append("When you are done, reply with a short summary of what you changed and no tool calls.")
        lines.append(f"Tool calls left: {self.tool_calls_left()}.")
        return "\n".join(lines)

    def repair_message(self, result):
        output = truncate_middle(format_command_output(result), self.config.max_output_chars)[0]
        lines = [
            f"The test command failed (repair attempt {self.repair_attempts} of {self.config.max_repair_attempts}).",
            "",
            output,
            "",
            "Find the cause and fix it with the edit tools. Do not weaken or delete tests unless the task asks for it.",
            "When done, reply with a short summary and no tool calls.",
            f"Tool calls left: {self.tool_calls_left()}.",
        ]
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
        )


def tests_passed(result):
    return not result.error and not result.timed_out and result.exit_code == 0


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
