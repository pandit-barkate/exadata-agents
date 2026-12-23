"""Fixed safety rules. They catch known mistakes; they do not replace the DBA reading the plan."""
import hashlib
import json
import re

FORBIDDEN = [
    (r"\brm\s+(-\w+\s+)*-\w*[rR]\w*\s+(-\w+\s+)*[\"']?(/|/\*|/(u01|u02|etc|usr|var|home|opt|boot)/?)[\"']?(\s|;|$)", "recursive delete of a system path"),
    (r"\bmkfs|\bwipefs|\bdd\b[^\n]*\bof=/dev/", "writes to a raw device"),
    (r"\bdrop\s+(pluggable\s+)?database\b", "drops a database"),
    (r"\bdrop\s+(tablespace|diskgroup|user|table)\b", "drops data"),
    (r"\btruncate\s+table\b", "truncates a table"),
    (r"\bdrop\s+(celldisk|griddisk|flashcache|flashlog)\b", "drops cell storage"),
    (r"\bresetlogs\b", "opens with resetlogs"),
    (r"\bshutdown\s+abort\b", "shutdown abort"),
    (r"\brmdbs?\b|\brm\b[^\n]*\.(dbf|ctl|arc)\b", "deletes database files at OS level"),
    (r"\b(reboot|poweroff|halt)\b|\binit\s+[06]\b|\bshutdown\s+-[rh]\b", "reboots its own host"),
    (r"\b(curl|wget)\b[^\n]*\|\s*(ba|k)?sh\b", "runs a downloaded script"),
    (r"--nobackup\b|-nobackup\b", "skips the node backup"),
    (r"\bidentified\s+by\b", "contains a password"),
]
FORBIDDEN = [(re.compile(p, re.I), why) for p, why in FORBIDDEN]


def render_step(inventory, step):
    """The exact target and script that will run."""
    return {"host": step["host"], "user": inventory.user(step["host"], step["role"]),
            "timeout_minutes": step["timeout_minutes"],
            "script": "set -eo pipefail\n" + inventory.environment(step["host"], step["env"]) + step["command"] + "\n"}


def plan_hash(inventory, case):
    """Covers everything that runs, so an approval is good for exactly one plan and attempt."""
    content = [case["number"], case["attempt"], [render_step(inventory, s) for s in case["plan"]["steps"]]]
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def cluster_name(inventory, plan):
    return inventory.host_cluster[plan["steps"][0]["host"]]


def check_plan(case, inventory, remote):
    problems = []
    plan = case["plan"]
    known = json.dumps([case["ticket"], case["notes"], case["evidence"]])
    if not plan["steps"]:
        problems.append("the plan has no steps")
    if not plan["validation"]:
        problems.append("the plan has no validation checks")
    clusters = set()
    for n, step in enumerate(plan["steps"], 1):
        command = step["command"]
        try:
            render_step(inventory, step)
            clusters.add(inventory.host_cluster[step["host"]])
        except ValueError as e:
            problems.append(f"step {n}: {e}")
            continue
        for pattern, why in FORBIDDEN:
            if pattern.search(command):
                problems.append(f"step {n}: not allowed: {why}")
        if not command.strip():
            problems.append(f"step {n}: empty command")
        if not step["rollback"].strip():
            problems.append(f"step {n}: no rollback")
        if not 1 <= step["timeout_minutes"] <= 2880:
            problems.append(f"step {n}: timeout must be 1 to 2880 minutes")
        if re.search(r"\bsqlplus\b", command) and not re.search(r"whenever\s+sqlerror\s+exit", command, re.I):
            problems.append(f"step {n}: sqlplus without 'whenever sqlerror exit failure'")
        for placeholder in re.findall(r"(?<!<)<[A-Za-z][\w -]*>", command):
            problems.append(f"step {n}: placeholder {placeholder}")
        for number in sorted(set(re.findall(r"(?<![\w.])[23]\d{7}(?![\w.])", command))):
            if number not in known:
                problems.append(f"step {n}: patch number {number} is not in the ticket, notes or evidence")
        if inventory.cluster_of(step["host"])["platform"] == "exacs":
            if re.search(r"-(cells|ibswitches|roceswitches)\b|\bcellcli\b", command):
                problems.append(f"step {n}: storage and switches on ExaCS are managed by Oracle")
            if re.search(r"\bopatchauto\b", command):
                problems.append(f"step {n}: use dbaascli on ExaCS, not opatchauto")
    if len(clusters) > 1:
        problems.append("the plan touches more than one cluster")
    for check in plan["validation"]:
        try:
            remote.render_check(check["name"], check["host"], check["db"])
        except ValueError as e:
            problems.append(f"validation: {e}")
    return problems
