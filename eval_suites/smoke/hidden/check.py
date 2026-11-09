"""Hidden check for the smoke suite: answer.txt holds 42."""

import json
from pathlib import Path

failures = []
path = Path("answer.txt")
if not path.is_file():
    failures.append("answer.txt is missing")
elif path.read_text(errors="replace").strip() != "42":
    failures.append("answer.txt does not contain 42")
print(
    "FISHBOWL_RESULT "
    + json.dumps({"passed": 0 if failures else 1, "total": 1, "failures": failures})
)
