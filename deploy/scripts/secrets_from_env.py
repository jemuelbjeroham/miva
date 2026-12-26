"""make gke-secrets: copy the values you already keep in .env (and the gitignored policy files below) into this
environment's empty Secret Manager secrets. Only secrets Terraform made, only those still empty, only those you have
a value for. Values go to gcloud on stdin and are never printed or written anywhere else.
    python deploy/scripts/secrets_from_env.py staging
    python deploy/scripts/secrets_from_env.py staging --update GOOGLE_CALENDAR_REFRESH_TOKEN   # renew a set value
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TF = ROOT / "infra" / "terraform"
# Secrets that are whole files, kept locally only (gitignored). In the pods they are files under the secrets mount,
# found through a setting (PEOPLE_LOCAL_FILE in the chart's config).
FILES = {
    "PEOPLE_LOCAL_YAML": ROOT / "policies" / "people.local.yaml",
    "PHONE_DIRECTORY_YAML": ROOT / "policies" / "phone_directory.yaml",
}


def dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, val = line.split("=", 1)
        k = k.removeprefix("export ").strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        if val:
            out[k] = val
    return out


def main(env: str, update: set[str]) -> int:
    project = json.loads(subprocess.run(["terraform", "output", "-json", "deploy_values"], cwd=TF, check=True,
                                        capture_output=True, text=True).stdout)["project"]  # fmt: skip
    wanted = json.loads(subprocess.run(["terraform", "output", "-json", "secrets_to_fill"], cwd=TF, check=True,
                                       capture_output=True, text=True).stdout)  # fmt: skip
    have = dotenv(ROOT / ".env")
    have.update({name: path.read_text() for name, path in FILES.items() if path.is_file() and path.read_text().strip()})
    for name in sorted(update - set(wanted)):
        print(f"  unknown  {name} (not a secret Terraform made)")
    for name in wanted:
        source = FILES[name].name if name in FILES else ".env"
        versions = subprocess.run(["gcloud", "secrets", "versions", "list", name, "--project", project,
                                   "--filter=state:ENABLED", "--limit=1", "--format=value(name)"],
                                  check=True, capture_output=True, text=True).stdout.strip()  # fmt: skip
        if versions and name not in update:
            print(f"  set      {name}")
        elif name in have:
            subprocess.run(["gcloud", "secrets", "versions", "add", name, "--project", project, "--data-file=-"],
                           input=have[name], text=True, check=True, capture_output=True)  # fmt: skip
            print(f"  {'renewed' if versions else 'added  '}  {name} (from {source}; restart its pods to use it)")
        else:
            print(f"  {'set    ' if versions else 'empty  '}  {name} (not in {source})")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("env", nargs="?", default="staging")
    ap.add_argument("--update", default="", help="comma-separated secrets to renew even though they have a value")
    a = ap.parse_args()
    sys.exit(main(a.env, {n.strip() for n in a.update.split(",") if n.strip()}))
