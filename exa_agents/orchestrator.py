import getpass
from datetime import datetime, timedelta, timezone

from . import agents, policy
from .config import redact
from .remote import StepFailed
from .servicenow import ServiceNowError

MAX_CHECK_ROUNDS = 5
MAX_REVISIONS = 2
MAX_ERRORS = 3


def now():
    return datetime.now(timezone.utc)


def stamp(t=None):
    return (t or now()).strftime("%Y-%m-%d %H:%M:%S")


class CaseError(Exception):
    pass


class Orchestrator:
    """Moves each ticket through the stages. State is saved after every change, so a restart continues safely.

    new -> verifying -> awaiting_approval -> approved -> executing -> validating -> updating -> done
    Stops for the DBA at: awaiting_approval, needs_info, blocked. Ends at: done, dry_run_done, rejected.
    """

    def __init__(self, config, llm, snow, remote, records, log=print):
        self.config, self.llm, self.snow, self.remote, self.records = config, llm, snow, remote, records
        self.inventory = config["inventory"]
        self.log = log
        self.handlers = {"new": self.diagnose, "verifying": self.verify, "approved": self.start,
                         "executing": self.execute, "validating": self.validate, "updating": self.update}

    # Running

    def collect(self):
        for ticket in self.snow.new_tickets():
            if self.records.exists(ticket["number"]):
                continue
            case = {"number": ticket["number"], "ticket": ticket, "stage": "new", "message": "", "attempt": 1,
                    "notes": [], "evidence": [], "plan": None, "review": None, "revisions": 0, "approval": None,
                    "jobs": [], "after": [], "validation": None, "previous": [], "history": [], "errors": 0,
                    "blocked_from": None, "updated": stamp()}
            self.move(case, "new", "picked up from ServiceNow")

    def run_all(self):
        try:
            self.collect()
        except ServiceNowError as e:
            self.log(f"ServiceNow: {e}")
        for case in self.records.all():
            if case["stage"] in self.handlers:
                self.advance(case["number"])

    def advance(self, number):
        with self.records.lock(number) as mine:
            if not mine:
                self.log(f"{number}: another process is working on it")
                return
            case = self.records.load(number)
            while case["stage"] in self.handlers:
                before = case["stage"]
                try:
                    self.handlers[before](case)
                    case["errors"] = 0
                except Exception as e:
                    case["errors"] += 1
                    case["message"] = redact(f"{type(e).__name__}: {e}")
                    self.log(f"{number}: {before} failed: {case['message']}")
                    if case["errors"] >= MAX_ERRORS:
                        self.block(case, case["message"])
                    else:
                        self.records.save(case)
                    return
                if case["stage"] == before:
                    return

    def move(self, case, stage, event):
        case.update(stage=stage, message=event, updated=stamp())
        case["history"].append({"time": stamp(), "event": event})
        self.records.save(case)
        self.records.commit(case, self.inventory)
        self.log(f"{case['number']}: {stage}: {event}")

    def block(self, case, why):
        case["blocked_from"] = case["stage"]
        self.move(case, "blocked", why)

    # Stages

    def diagnose(self, case):
        for round_no in range(MAX_CHECK_ROUNDS + 1):
            last = round_no == MAX_CHECK_ROUNDS
            reply = agents.issue_agent(self.llm, case, self.inventory, self.remote.checks, last)
            if reply["action"] == "need_info":
                return self.move(case, "needs_info", redact(reply["question"] or reply["reason"]))
            if reply["action"] == "propose" and reply["plan"]:
                case["plan"], case["review"] = reply["plan"], None
                return self.move(case, "verifying", f"solution proposed: {reply['plan']['summary']}")
            if last or not reply["checks"]:
                break
            for check in reply["checks"][:20]:
                self.log(f"{case['number']}: check {check['name']} on {check['host']} {check['db']}")
                case["evidence"].append(self.remote.run_check(check["name"], check["host"], check["db"]))
            self.records.save(case)
        self.move(case, "needs_info", "The Issue agent could not reach a solution. Add a note with more detail.")

    def verify(self, case):
        problems = policy.check_plan(case, self.inventory, self.remote)
        if problems:
            review = {"verdict": "revise", "summary": "Stopped by fixed safety rules.",
                      "issues": [{"severity": "critical", "text": p} for p in problems]}
        else:
            review = agents.verify_agent(self.llm, case, self.inventory)
            if any(i["severity"] == "critical" for i in review["issues"]) and review["verdict"] == "approve":
                review["verdict"] = "revise"
        case["review"] = review
        if review["verdict"] == "approve":
            return self.move(case, "awaiting_approval", "verified, waiting for DBA approval")
        if case["revisions"] >= MAX_REVISIONS:
            return self.block(case, f"plan still not accepted after {MAX_REVISIONS} revisions: {review['summary']}")
        case["revisions"] += 1
        self.move(case, "new", f"verify agent asked for changes: {review['summary']}")

    def gate(self, case):
        """Everything that must still be true just before execution. Returns a reason to wait, or None."""
        approval = case["approval"]
        if not approval or approval["hash"] != policy.plan_hash(self.inventory, case):
            case["approval"] = None
            self.move(case, "awaiting_approval", "the plan or inventory changed after approval, approve again")
            return "changed"
        if approval["change"]:
            implement, start, end = self.snow.change_window(approval["change"])
            if now() > end:
                case["approval"] = None
                self.move(case, "awaiting_approval", f"window of {approval['change']} has ended, approve again")
                return "ended"
            if now() < start:
                return f"waiting for {approval['change']} window, starts {stamp(start)} UTC"
            if not implement:
                return f"waiting for {approval['change']} to be in Implement state"
        elif now() > datetime.fromisoformat(approval["expires"]):
            case["approval"] = None
            self.move(case, "awaiting_approval", "approval expired, approve again")
            return "expired"
        return None

    def start(self, case):
        if self.config["mode"] != "live":
            return self.move(case, "dry_run_done", "dry run: approved steps were not executed")
        wait = self.gate(case)
        if wait:
            if case["stage"] == "approved" and case["message"] != wait:
                case["message"] = wait
                self.records.save(case)
                self.log(f"{case['number']}: {wait}")
            return
        self.move(case, "executing", "execution started")

    def execute(self, case):
        """No model here: runs the approved scripts in order and stops at the first failure."""
        if self.config["mode"] != "live":
            return self.block(case, "mode is not live")
        if not case["approval"] or case["approval"]["hash"] != policy.plan_hash(self.inventory, case):
            return self.block(case, "the plan or inventory no longer matches the approval")
        cluster = policy.cluster_name(self.inventory, case["plan"])
        with self.records.lock(f"cluster-{cluster}") as mine:
            if not mine:
                self.log(f"{case['number']}: waiting, another ticket is changing {cluster}")
                return
            steps = case["plan"]["steps"]
            for n, step in enumerate(steps, 1):
                if len(case["jobs"]) >= n and case["jobs"][n - 1]["result"] == "success":
                    continue
                if len(case["jobs"]) < n:
                    case["jobs"].append({"id": f"{case['number']}-{case['approval']['hash'][:12]}-{n}",
                                         "started": stamp(), "finished": "", "result": "running", "output": ""})
                job = case["jobs"][n - 1]
                self.records.save(case)
                self.log(f"{case['number']}: step {n} of {len(steps)}: {step['title']} on {step['host']}")
                run = policy.render_step(self.inventory, step)
                try:
                    job["output"] = self.remote.run_job(run["host"], run["user"], run["script"], job["id"],
                                                        run["timeout_minutes"], self.log)
                except StepFailed as e:
                    job["output"] = e.output
                    if not e.still_running:
                        job.update(result="failed", finished=stamp())
                    return self.block(case, f"step {n} ({step['title']}) failed: {e} Rollback: {step['rollback']}")
                job.update(result="success", finished=stamp())
                self.records.save(case)
                self.records.commit(case, self.inventory)
        self.move(case, "validating", f"all {len(steps)} steps finished")

    def validate(self, case):
        after = [self.remote.run_check(c["name"], c["host"], c["db"]) for c in case["plan"]["validation"]]
        case["after"] = after
        case["validation"] = agents.validator_agent(self.llm, case, after)
        if case["validation"]["resolved"]:
            self.move(case, "updating", f"validated: {case['validation']['summary']}")
        else:
            self.block(case, f"validation says not fixed: {case['validation']['summary']}")

    def update(self, case):
        v = case["validation"]
        actions = "\n".join(f"{n}. {s['title']}" for n, s in enumerate(case["plan"]["steps"], 1))
        note = redact(f"{v['ticket_note']}\n\nRoot cause: {v['rca']['root_cause']}\n\nActions taken:\n{actions}\n\n"
                      "Prepared with automated assistance and approved by the DBA team.")
        self.move(case, "done", self.snow.update(case["ticket"], note))

    # DBA decisions

    def open_case(self, number, *stages):
        if not self.records.exists(number):
            raise CaseError(f"{number} not found")
        case = self.records.load(number)
        if stages and case["stage"] not in stages:
            raise CaseError(f"{number} is in stage {case['stage']}, expected {' or '.join(stages)}")
        return case

    def decide(self, number, stages, action):
        with self.records.lock(number) as mine:
            if not mine:
                raise CaseError(f"{number} is being worked on by another process")
            action(self.open_case(number, *stages))

    def approve(self, number, seen_hash, change=""):
        def action(case):
            digest = policy.plan_hash(self.inventory, case)
            if digest != seen_hash:
                raise CaseError("the plan changed while you were reading it")
            chg = change or (number if case["ticket"]["table"] == "change_request" else "")
            needed = case["plan"]["category"] in self.config.get("approval", {}).get("change_required_for", [])
            if needed and not chg and self.config["mode"] == "live":
                raise CaseError(f"{case['plan']['category']} needs a change: approve {number} --change CHG...")
            if chg:
                self.snow.change_window(chg)
            hours = self.config.get("approval", {}).get("valid_hours", 24)
            case["approval"] = {"hash": digest, "by": getpass.getuser(), "time": stamp(), "change": chg,
                                "expires": (now() + timedelta(hours=hours)).isoformat()}
            self.move(case, "approved", f"approved by {case['approval']['by']}")
        self.decide(number, ["awaiting_approval"], action)

    def reject(self, number, reason):
        self.decide(number, ["awaiting_approval", "needs_info", "blocked", "approved"],
                    lambda case: self.move(case, "rejected", f"rejected by DBA: {redact(reason)}"))

    def retry(self, number, note):
        """Start again with fresh evidence and the DBA's note."""
        def action(case):
            if any(j["result"] == "running" for j in case["jobs"]):
                raise CaseError("a step may still be running. Use resume to attach to it first.")
            if case["plan"]:
                case["previous"].append({"plan": case["plan"], "review": case["review"], "steps_run": case["jobs"],
                                         "ended": case["message"]})
            if note:
                case["notes"].append(redact(note))
            case.update(attempt=case["attempt"] + 1, evidence=[], plan=None, review=None, revisions=0,
                        approval=None, jobs=[], after=[], validation=None, errors=0, blocked_from=None)
            self.move(case, "new", "restarted by DBA")
        self.decide(number, ["awaiting_approval", "needs_info", "blocked", "rejected", "dry_run_done"], action)

    def resume(self, number):
        """Continue a blocked ticket where it stopped. A started step is attached to, never run twice."""
        def action(case):
            case["errors"] = 0
            self.move(case, case["blocked_from"], "resumed by DBA")
        self.decide(number, ["blocked"], action)
