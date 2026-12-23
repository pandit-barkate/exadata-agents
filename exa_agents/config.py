import re
import tomllib
from pathlib import Path

HERE = Path(__file__).parent
CATEGORIES = ["database_issue", "database_patching", "grid_patching",
              "grid_upgrade", "image_patching", "image_upgrade"]
SAFE_NAME = re.compile(r"[A-Za-z0-9_.$#+-]+")
SAFE_PATH = re.compile(r"/[A-Za-z0-9_./+-]+")


class ConfigError(Exception):
    pass


def load(path):
    try:
        with open(path, "rb") as f:
            config = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"{path} not found. Copy config.example.toml to config.toml and edit it.")
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}")
    if config.get("mode") not in ("dry_run", "live"):
        raise ConfigError('mode must be "dry_run" or "live"')
    config["base"] = Path(path).resolve().parent
    config["inventory"] = Inventory(config.get("clusters", {}))
    return config


def load_checks():
    with open(HERE / "checks.toml", "rb") as f:
        return tomllib.load(f)


class Inventory:
    """Hosts and databases the agents may touch. Values end up in shell scripts, so they are checked here."""

    def __init__(self, clusters):
        self.clusters = clusters
        self.host_cluster = {}
        for cname, c in clusters.items():
            if c.get("platform") not in ("onprem", "exacs"):
                raise ConfigError(f'{cname}: platform must be "onprem" or "exacs"')
            self._check(SAFE_PATH, c, "grid_home", cname)
            c.setdefault("grid_user", "grid")
            c.setdefault("oracle_user", "oracle")
            for key in ("grid_user", "oracle_user"):
                self._check(SAFE_NAME, c, key, cname)
            if c["platform"] == "onprem":
                self._check(SAFE_PATH, c, "cell_group", cname)
            for host, node in c.get("nodes", {}).items():
                if host in self.host_cluster:
                    raise ConfigError(f"host {host} is listed twice")
                if not node.get("ssh") or node["ssh"].startswith("-"):
                    raise ConfigError(f"{host}: bad or missing ssh target")
                self._check(SAFE_NAME, node, "asm_sid", host)
                self.host_cluster[host] = cname
            for dname, db in c.setdefault("databases", {}).items():
                self._check(SAFE_PATH, db, "oracle_home", dname)
                db.setdefault("db_unique_name", dname)
                self._check(SAFE_NAME, db, "db_unique_name", dname)
                for host in db.get("instances", {}):
                    if host not in c.get("nodes", {}):
                        raise ConfigError(f"{dname}: unknown host {host}")
                    self._check(SAFE_NAME, db["instances"], host, dname)

    @staticmethod
    def _check(pattern, table, key, where):
        if not pattern.fullmatch(str(table.get(key, ""))):
            raise ConfigError(f"{where}: bad or missing {key}")

    def cluster_of(self, host):
        if host not in self.host_cluster:
            raise ValueError(f"host {host!r} is not in the inventory")
        return self.clusters[self.host_cluster[host]]

    def user(self, host, role):
        cluster = self.cluster_of(host)
        users = {"root": "root", "grid": cluster["grid_user"], "oracle": cluster["oracle_user"]}
        if role not in users:
            raise ValueError(f"unknown role {role!r}")
        return users[role]

    def environment(self, host, env):
        """Shell lines that set the Oracle environment. env is none, grid or a database name."""
        cluster = self.cluster_of(host)
        if env == "none":
            return ""
        if env == "grid":
            home, sid = cluster["grid_home"], cluster["nodes"][host]["asm_sid"]
        else:
            db = cluster["databases"].get(env)
            if not db or host not in db.get("instances", {}):
                raise ValueError(f"database {env!r} has no instance on {host}")
            home, sid = db["oracle_home"], db["instances"][host]
        return (f"export ORACLE_HOME='{home}' ORACLE_SID='{sid}'\n"
                "export PATH=\"$ORACLE_HOME/bin:$PATH\"\n")

    def summary(self):
        """What the agents see. SSH targets are left out."""
        return {name: {"platform": c["platform"], "grid_home": c["grid_home"],
                       "cell_group": c.get("cell_group"), "hosts": list(c.get("nodes", {})),
                       "databases": c["databases"]} for name, c in self.clusters.items()}


SECRETS = [
    (re.compile(r"(?i)(identified\s+by\s+(?:values\s+)?)(\"[^\"]*\"|'[^']*'|\S+)"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:password|passwd|pwd|secret|token|api_?key)\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"), r"\1[REDACTED]"),
    (re.compile(r"\b([A-Za-z]\w*)/([^\s/@]+)@(?=[\w/])"), r"\1/[REDACTED]@"),
    (re.compile(r"(://[^\s/:@]+:)[^\s/@]+@"), r"\1[REDACTED]@"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[REDACTED KEY]"),
]


def redact(text):
    for pattern, replacement in SECRETS:
        text = pattern.sub(replacement, text)
    return text


def clip(text, limit=15000):
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n[... {len(text) - limit} characters cut ...]\n{text[-half:]}"
