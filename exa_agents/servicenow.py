import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .config import redact

FIELDS = ["number", "sys_id", "short_description", "description", "priority", "state", "opened_at", "cmdb_ci"]


class ServiceNowError(Exception):
    pass


class ServiceNow:
    def __init__(self, settings):
        self.settings = settings
        self.url = settings["url"].rstrip("/")
        if not self.url.startswith("https://"):
            raise ServiceNowError("servicenow url must start with https://")
        if os.environ.get("SNOW_TOKEN"):
            self.auth = "Bearer " + os.environ["SNOW_TOKEN"]
        elif os.environ.get("SNOW_USER") and os.environ.get("SNOW_PASSWORD"):
            pair = f"{os.environ['SNOW_USER']}:{os.environ['SNOW_PASSWORD']}"
            self.auth = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            raise ServiceNowError("set SNOW_USER and SNOW_PASSWORD, or SNOW_TOKEN")

    def request(self, method, path, params=None, body=None):
        url = f"{self.url}/api/now/table/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None)
        req.add_header("Authorization", self.auth)
        req.add_header("Accept", "application/json")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)["result"]
        except urllib.error.HTTPError as e:
            raise ServiceNowError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}")
        except (OSError, ValueError, KeyError) as e:
            raise ServiceNowError(f"request failed: {e}")

    def new_tickets(self):
        tickets = []
        for source in self.settings.get("sources", []):
            rows = self.request("GET", source["table"], {
                "sysparm_query": source["query"] + "^ORDERBYopened_at", "sysparm_fields": ",".join(FIELDS),
                "sysparm_display_value": "true", "sysparm_exclude_reference_link": "true", "sysparm_limit": "50"})
            for row in rows:
                ticket = {k: redact(str(row.get(k) or "")) for k in FIELDS}
                if not re.fullmatch(r"[A-Z]+\d+", ticket["number"]) or not re.fullmatch(r"\w{32}", ticket["sys_id"]):
                    continue
                ticket["table"] = source["table"]
                tickets.append(ticket)
        return tickets

    def change_window(self, number):
        """Returns (is in implement state, start, end) for a change request. Times are UTC."""
        if not re.fullmatch(r"CHG\d+", number):
            raise ServiceNowError(f"{number!r} is not a change number")
        rows = self.request("GET", "change_request", {
            "sysparm_query": f"number={number}", "sysparm_fields": "state,start_date,end_date",
            "sysparm_display_value": "false", "sysparm_limit": "1"})
        if not rows:
            raise ServiceNowError(f"change {number} not found")
        try:
            start, end = (datetime.strptime(rows[0][k], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                          for k in ("start_date", "end_date"))
        except (ValueError, KeyError):
            raise ServiceNowError(f"change {number} has no planned start and end")
        return rows[0].get("state") == str(self.settings.get("change_implement_state", "-1")), start, end

    def update(self, ticket, note):
        """Add a work note. Returns text saying what was done."""
        path = f"{ticket['table']}/{ticket['sys_id']}"
        body = {"work_notes": note}
        resolve = self.settings.get("auto_resolve") and ticket["table"] == "incident"
        if resolve:
            body.update(state="6", close_code=self.settings.get("close_code", "Solution provided"), close_notes=note)
        result = self.request("PATCH", path, body=body)
        if not resolve:
            return "work note added"
        if str(result.get("state")) != "6":
            raise ServiceNowError("ServiceNow accepted the update but the incident is not Resolved. Check close_code.")
        return "work note added and incident resolved"
