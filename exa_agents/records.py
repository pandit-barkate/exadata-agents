import fcntl
import json
import os
import subprocess
from contextlib import contextmanager
from pathlib import Path

from .policy import render_step


class Records:
    """One folder per ticket, committed to git after every stage and pushed if a remote is set."""

    def __init__(self, directory, remote="", log=print):
        self.dir = Path(directory)
        self.log = log
        self.locks = self.dir / ".locks"
        self.locks.mkdir(parents=True, exist_ok=True)
        if not (self.dir / ".git").exists():
            self.git("init", "-q", "-b", "main")
            (self.dir / ".gitignore").write_text(".locks/\n*.tmp\n")
        self.remote = remote
        if remote:
            if self.git("remote", "get-url", "origin", check=False).returncode:
                self.git("remote", "add", "origin", remote)
            else:
                self.git("remote", "set-url", "origin", remote)

    def git(self, *args, check=True):
        p = subprocess.run(["git", "-C", str(self.dir), "-c", "user.name=exa-agents",
                            "-c", "user.email=exa-agents@localhost", "-c", "commit.gpgsign=false", *args],
                           capture_output=True, text=True, timeout=120)
        if check and p.returncode:
            raise RuntimeError(f"git {args[0]}: {p.stderr.strip()}")
        return p

    @contextmanager
    def lock(self, name, wait=False):
        """Yields False if another process holds the lock."""
        with open(self.locks / name, "w") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            yield True

    def exists(self, number):
        return (self.dir / number / "state.json").exists()

    def load(self, number):
        return json.loads((self.dir / number / "state.json").read_text())

    def all(self):
        return [json.loads(p.read_text()) for p in sorted(self.dir.glob("*/state.json"))]

    def write(self, number, name, text):
        path = self.dir / number / name
        path.parent.mkdir(exist_ok=True)
        tmp = path.with_name(name + ".tmp")
        with open(tmp, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)

    def save(self, case):
        self.write(case["number"], "state.json", json.dumps(case, indent=1))

    def commit(self, case, inventory):
        """Never stops the work: a failed commit or push is reported and retried with the next one."""
        number = case["number"]
        if case["plan"]:
            self.write(number, "plan.md", plan_text(case, inventory))
        if case["validation"]:
            self.write(number, "rca.md", rca_text(case))
        try:
            with self.lock("git", wait=True):
                (self.dir / "STATUS.md").write_text(status_text(self.all()))
                self.git("add", "-A")
                if self.git("diff", "--cached", "--quiet", check=False).returncode:
                    self.git("commit", "-q", "-m", f"{number}: {case['stage']}")
                if self.remote:
                    self.git("push", "-q", "-u", "origin", "main")
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            self.log(f"  WARNING: records not saved to GitHub: {e}")


def cell(text):
    return " ".join(str(text).split()).replace("|", "\\|")


def fence(text):
    ticks = "```"
    while ticks in text:
        ticks += "`"
    return f"{ticks}\n{text.rstrip()}\n{ticks}"


def status_text(cases):
    lines = ["# Status", "", "| Ticket | Stage | Issue | Detail | Updated |", "|---|---|---|---|---|"]
    for c in cases:
        lines.append(f"| {c['number']} | {c['stage']} | {cell(c['ticket']['short_description'])} "
                     f"| {cell(c['message'])[:200]} | {c['updated']} |")
    return "\n".join(lines) + "\n"


def plan_text(case, inventory):
    plan, review = case["plan"], case["review"]
    lines = [f"# Plan for {case['number']}, attempt {case['attempt']}", "",
             f"Issue: {case['ticket']['short_description']}", f"Category: {plan['category']}",
             f"Root cause: {plan['root_cause']}", f"Confidence: {plan['confidence']}",
             f"Impact: {plan['impact']}", f"Solution: {plan['summary']}", ""]
    if review:
        lines += [f"Verify agent: {review['verdict']}. {review['summary']}"]
        lines += [f"- {i['severity']}: {i['text']}" for i in review["issues"]] + [""]
    for n, step in enumerate(plan["steps"], 1):
        lines += [f"## Step {n}: {step['title']}", ""]
        try:
            r = render_step(inventory, step)
            target, script = f"{r['user']} on {r['host']}", r["script"]
        except ValueError as e:
            target, script = f"INVALID: {e}", step["command"]
        lines += [f"Runs as: {target}, timeout {step['timeout_minutes']} min",
                  f"Risk: {step['risk']}, downtime: {'YES' if step['downtime'] else 'no'}",
                  fence(script), f"Expected: {step['expected']}", f"Rollback: {step['rollback']}", ""]
    lines += ["## Validation checks", ""]
    lines += [f"- {c['name']} on {c['host']} {c['db']}".rstrip() for c in plan["validation"]]
    return "\n".join(lines) + "\n"


def rca_text(case):
    v, rca, approval = case["validation"], case["validation"]["rca"], case["approval"] or {}
    lines = [f"# Root cause analysis: {case['number']}", "",
             "## 1. Summary", "", v["summary"], "",
             f"Result: {'Resolved' if v['resolved'] else 'NOT resolved'}", "",
             "## 2. Issue", "", rca["issue"], "", "## 3. Impact", "", rca["impact"], "",
             "## 4. Timeline (UTC)", "", "| Time | Event |", "|---|---|",
             f"| {cell(case['ticket']['opened_at'])} (ServiceNow time) | Ticket opened |"]
    lines += [f"| {h['time']} | {cell(h['event'])[:200]} |" for h in case["history"]]
    lines += ["", "## 5. Root cause", "", rca["root_cause"], "", "## 6. Resolution", "", rca["resolution"], "",
              "## 7. Actions taken", "", "| No. | Action | Host | Started | Finished | Result |", "|---|---|---|---|---|---|"]
    for n, (step, job) in enumerate(zip(case["plan"]["steps"], case["jobs"]), 1):
        lines.append(f"| {n} | {cell(step['title'])} | {step['host']} | {job['started']} | {job['finished']} | {job['result']} |")
    lines += ["", f"Approved by: {approval.get('by', '')} at {approval.get('time', '')}"
              + (f", change {approval['change']}" if approval.get("change") else ""), "",
              "## 8. Preventive actions", "", "| No. | Action | Priority | Owner | Due date |", "|---|---|---|---|---|"]
    lines += [f"| {n} | {cell(a['action'])} | {a['priority']} | To be assigned | To be assigned |"
              for n, a in enumerate(rca["preventive_actions"], 1)]
    return "\n".join(lines) + "\n"
