"""Practice run with a made-up ticket and a simulated Exadata. Nothing real is contacted."""
import json
import re
from datetime import timedelta

from .config import HERE, Inventory
from .orchestrator import now
from .remote import Remote, StepFailed

CONFIG = {
    "mode": "live",
    "approval": {"valid_hours": 24, "change_required_for": ["database_patching", "image_patching"]},
    "clusters": {"demo": {
        "platform": "onprem", "grid_home": "/u01/app/19.0.0.0/grid", "cell_group": "/root/cell_group",
        "nodes": {"exadb01": {"ssh": "demo", "asm_sid": "+ASM1"}, "exadb02": {"ssh": "demo", "asm_sid": "+ASM2"}},
        "databases": {"FINPRD": {"oracle_home": "/u01/app/oracle/product/19.0.0.0/dbhome_1",
                                 "instances": {"exadb01": "FINPRD1", "exadb02": "FINPRD2"}}}}}}
CONFIG["inventory"] = Inventory(CONFIG["clusters"])

TICKET = {"number": "INC0010001", "sys_id": "0" * 32, "table": "incident", "priority": "2 - High", "state": "New",
          "short_description": "FINPRD: invoice posting fails with ORA-01653",
          "description": "Invoice posting in PDB FINPDB1 fails: ORA-01653: unable to extend table "
                         "FINAPP.INVOICES by 8192 in tablespace FINDATA. Started this morning.",
          "opened_at": "2026-01-10 08:12:00", "cmdb_ci": "FINPRD"}

DATAFILE = "+DATAC1/FINPRD/F1D2/DATAFILE/findata"
OUTPUT = {
    "asm_diskgroups": """State    Type  Rebal  Sector  Total_MB   Free_MB    Req_mir_free_MB  Usable_file_MB  Offline_disks  Name
MOUNTED  HIGH  N      512     219414528  141557760  0                47185920        0              DATAC1/
MOUNTED  HIGH  N      512     54853632   42991616   0                14330538        0              RECOC1/""",
    "db_status": """Instance FINPRD1 is running on node exadb01 with online services finapp. Instance status: Open.
Instance FINPRD2 is running on node exadb02 with online services finapp. Instance status: Open.""",
    "db_instances": """1 FINPRD1 OPEN 19.24.0.0.0
2 FINPRD2 OPEN 19.24.0.0.0
FINPRD FINPRD PRIMARY READ WRITE ARCHIVELOG YES NO
1 CDB$ROOT READ WRITE NO
3 FINPDB1 READ WRITE NO""",
    "cluster_status": "exadb01: CRS-4537 online, CRS-4529 online, CRS-4533 online\nexadb02: CRS-4537 online, CRS-4529 online, CRS-4533 online",
    "alert_log": "2026-01-10T08:03:11 FINPDB1(3):ORA-1653: unable to extend table FINAPP.INVOICES by 8192 in tablespace FINDATA [FINPDB1]",
    "dataguard_status": "no rows selected\nno rows selected\nno rows selected",
    "blocking_sessions": "no rows selected",
}
TABLESPACE = "CONTAINER  TABLESPACE_NAME  USED_PCT  USED_GB  MAX_GB  BIGFILE\nFINPDB1    FINDATA          {}\nFINPDB1    SYSAUX           31.2      10.0     32.0    NO\nCDB$ROOT   SYSTEM           4.1       1.3      32.0    NO"
FILES = "CONTAINER FILE_ID TABLESPACE_NAME FILE_NAME GB AUTOEXTENSIBLE MAX_GB\nFINPDB1 14 FINDATA " + DATAFILE + ".290.1 32.0 YES 32.0\nFINPDB1 15 FINDATA " + DATAFILE + ".291.1 32.0 YES 32.0\n{}\ndb_create_file_dest string +DATAC1"

STEP = {"title": "Add a datafile to FINDATA in FINPDB1", "host": "exadb01", "role": "oracle", "env": "FINPRD",
        "command": "sqlplus -s -L / as sysdba <<'EOF'\nwhenever sqlerror exit failure\nwhenever oserror exit failure\n"
                   "alter session set container=FINPDB1;\n"
                   "alter tablespace FINDATA add datafile '+DATAC1' size 32g;\nexit\nEOF",
        "risk": "low", "downtime": False, "timeout_minutes": 30, "expected": "Tablespace altered.",
        "rollback": "Drop the new datafile while it is still empty."}


class DemoServiceNow:
    ticket = TICKET

    def new_tickets(self):
        return [self.ticket]

    def change_window(self, number):
        return True, now() - timedelta(hours=1), now() + timedelta(hours=4)

    def update(self, ticket, note):
        print(f"\nWork note that would go to {ticket['number']}:\n{note}\n")
        return "work note added (demo)"


class DemoRemote(Remote):
    changed = False

    def run_check(self, name, host, db=""):
        try:
            self.render_check(name, host, db)
        except ValueError as e:
            return {"check": name, "host": host, "db": db, "rc": -1, "output": f"check could not run: {e}"}
        if name == "tablespace_usage":
            out = TABLESPACE.format("66.6      63.9     96.0    NO" if self.changed else "99.9      63.9     64.0    NO")
        elif name == "datafiles":
            out = FILES.format("FINPDB1 16 FINDATA " + DATAFILE + ".302.1 32.0 NO 0" if self.changed else "")
        else:
            out = OUTPUT.get(name, "not simulated in the demo, assume normal")
        return {"check": name, "host": host, "db": db, "rc": 0, "output": out}

    def run_job(self, host, user, script, job, timeout_minutes, log=print):
        log(f"  simulated as {user} on {host}")
        self.changed = self.changed or "add datafile" in script.lower()
        return "Session altered.\nTablespace altered."


class ImagePatchRemote(DemoRemote):
    """Node image update that fails in the backup phase. It succeeds only after the real cause is removed."""
    folder = HERE / "scenarios" / "image_patch"
    snapshot_removed = False

    def run_check(self, name, host, db=""):
        result = super().run_check(name, host, db)
        if result["rc"] == 0:
            names = [f"{name}.{host}.after.txt"] if self.changed else []
            for file in names + [f"{name}.{host}.txt"]:
                if (self.folder / file).exists():
                    result["output"] = (self.folder / file).read_text()
                    break
        return result

    def run_job(self, host, user, script, job, timeout_minutes, log=print):
        log(f"  simulated as {user} on {host}")
        return self.simulate_step(host, script)

    def simulate_step(self, host, script):
        code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
        out = ["[simulator: exit code 0. Output of commands other than lvremove and patchmgr is not simulated]"]
        if host == "exadb02" and re.search(r"\blvremove\b[^\n]*LVDbSys1Snap", code):
            self.snapshot_removed = True
            out.append('  Logical volume "LVDbSys1Snap" successfully removed.')
        if re.search(r"patchmgr\b[^\n]*--precheck", code.replace("\\\n", " ")):
            out.append("SUCCESS: dbnodeupdate.sh running a precheck on node(s).\nSUCCESS: Completed run of command: patchmgr precheck")
        if re.search(r"patchmgr\b[^\n]*--upgrade", code.replace("\\\n", " ")):
            if not self.snapshot_removed:
                raise StepFailed("exit code 1", "FAILED : dbnodeupdate.sh backup failed on one or more nodes")
            self.changed = True
            out.append("SUCCESS: dbnodeupdate.sh running a backup on 1 node(s).\nSUCCESS: Initiate update on node(s).\n"
                       "SUCCESS: Initiate reboot on node(s).\nSUCCESS: Initiate completion step from dbnodeupdate.sh on node(s)\n"
                       "INFO   : SUMMARY FOR ALL NODES: exadb02 has state: SUCCESS")
        return "\n".join(out)


def image_patch():
    snow = DemoServiceNow()
    snow.ticket = json.loads((ImagePatchRemote.folder / "ticket.json").read_text())
    return snow, ImagePatchRemote


class DemoClaude:
    """Fixed answers, so the demo needs no Claude login."""

    def ask(self, agent, system, prompt, schema):
        if agent == "issue":
            checks = [{"name": n, "host": "exadb01", "db": d} for n, d in
                      (("tablespace_usage", "FINPRD"), ("datafiles", "FINPRD"), ("asm_diskgroups", ""))]
            if '"check": "tablespace_usage"' not in prompt:
                return {"action": "run_checks", "reason": "confirm space", "checks": checks, "question": "", "plan": None}
            return {"action": "propose", "reason": "", "checks": [], "question": "", "plan": {
                "category": "database_issue", "summary": "Add a 32 GB datafile to FINDATA.",
                "root_cause": "FINDATA is at 99.9% and both of its datafiles are at their 32 GB maximum.",
                "confidence": "high", "impact": "No downtime. Invoice posting can continue after the step.",
                "steps": [STEP], "validation": [checks[0], {"name": "db_status", "host": "exadb01", "db": "FINPRD"}]}}
        if agent == "verify":
            return {"verdict": "approve", "summary": "Evidence supports the cause and DATAC1 has enough usable space.", "issues": []}
        return {"resolved": True, "summary": "FINDATA fell from 99.9% to 66.6% and both instances are open.",
                "ticket_note": "The storage area for invoice data was full. Space was added and posting can be retried.",
                "rca": {"issue": "Invoice posting failed with ORA-01653.", "impact": "Invoice posting was unavailable.",
                        "root_cause": "Tablespace FINDATA reached its maximum size.",
                        "resolution": "A 32 GB datafile was added.",
                        "preventive_actions": [{"action": "Alert when FINDATA passes 85%.", "priority": "high"}]}}
