import json
import subprocess
import tempfile

from .config import CATEGORIES, HERE


def obj(**properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def enum(*values):
    return {"type": "string", "enum": list(values)}


def array(items):
    return {"type": "array", "items": items}


STR, INT, BOOL = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
CHECK = obj(name=STR, host=STR, db=STR)
STEP = obj(title=STR, host=STR, role=enum("root", "oracle", "grid"), env=STR, command=STR,
           risk=enum("low", "medium", "high"), downtime=BOOL, timeout_minutes=INT, expected=STR, rollback=STR)
PLAN = obj(category=enum(*CATEGORIES), summary=STR, root_cause=STR, confidence=enum("low", "medium", "high"),
           impact=STR, steps=array(STEP), validation=array(CHECK))
ISSUE = obj(action=enum("run_checks", "propose", "need_info"), reason=STR, checks=array(CHECK), question=STR,
            plan={"anyOf": [PLAN, {"type": "null"}]})
REVIEW = obj(verdict=enum("approve", "revise", "reject"), summary=STR,
             issues=array(obj(severity=enum("critical", "major", "minor"), text=STR)))
VALIDATION = obj(resolved=BOOL, summary=STR, ticket_note=STR,
                 rca=obj(issue=STR, impact=STR, root_cause=STR, resolution=STR,
                         preventive_actions=array(obj(action=STR, priority=enum("high", "medium", "low")))))


class AgentError(Exception):
    pass


class Claude:
    """Calls the Claude Code CLI with no tools: the model can read what we send and answer, nothing else."""

    def __init__(self, settings):
        self.command = settings.get("command", "claude")
        self.model = settings.get("model", "opus")
        self.timeout = settings.get("timeout_seconds", 900)

    def ask(self, agent, system, prompt, schema):
        argv = [self.command, "-p", "--model", self.model, "--tools", "", "--safe-mode", "--strict-mcp-config",
                "--no-session-persistence", "--system-prompt", system, "--output-format", "json",
                "--json-schema", json.dumps(schema)]
        try:
            with tempfile.TemporaryDirectory() as empty:
                p = subprocess.run(argv, input=prompt, capture_output=True, text=True, timeout=self.timeout, cwd=empty)
        except FileNotFoundError:
            raise AgentError(f"{self.command} not found. Install Claude Code and log in.")
        except subprocess.TimeoutExpired:
            raise AgentError(f"{agent} agent: no answer in {self.timeout}s")
        try:
            reply = json.loads(p.stdout)
        except ValueError:
            raise AgentError(f"{agent} agent: {(p.stderr or p.stdout).strip()[-500:]}")
        if reply.get("is_error") or not isinstance(reply.get("structured_output"), dict):
            raise AgentError(f"{agent} agent: {str(reply.get('result'))[-500:]}")
        return reply["structured_output"]


def section(title, value):
    if not isinstance(value, str):
        value = json.dumps(value, indent=1)
    return f"<{title}>\n{value}\n</{title}>\n\n"


def prompt_file(name):
    return (HERE / "prompts" / f"{name}.md").read_text()


def runbooks():
    return "\n".join(p.read_text() for p in sorted((HERE / "runbooks").glob("*.md")))


def background(case):
    return (section("ticket", case["ticket"]) + section("dba_notes", case["notes"])
            + section("previous_attempts", case["previous"]) + section("evidence", case["evidence"]))


def issue_agent(llm, case, inventory, checks, last_round):
    catalog = {name: {k: c[k] for k in ("about", "env", "platforms") if k in c} for name, c in checks.items()}
    prompt = (section("runbooks", runbooks()) + section("inventory", inventory.summary())
              + section("check_catalog", catalog) + background(case))
    if case["plan"]:
        prompt += section("your_last_plan", case["plan"]) + section("review_to_address", case["review"])
    prompt += "Give your next action."
    if last_round:
        prompt += " No more checks are available: use propose or need_info."
    return llm.ask("issue", prompt_file("issue"), prompt, ISSUE)


def verify_agent(llm, case, inventory):
    prompt = (section("runbooks", runbooks()) + section("inventory", inventory.summary()) + background(case)
              + section("plan", case["plan"]) + "Review this plan.")
    return llm.ask("verify", prompt_file("verify"), prompt, REVIEW)


def validator_agent(llm, case, after):
    prompt = (background(case) + section("plan", case["plan"]) + section("step_results", case["jobs"])
              + section("checks_after_change", after) + "Validate the result and write the RCA.")
    return llm.ask("validate", prompt_file("validate"), prompt, VALIDATION)
