#!/usr/bin/env python3
"""Copy the gate outside any project and register its hooks in ~/.claude/settings.json."""
import json
import os
import shutil
import sys
import tempfile

source = os.path.dirname(os.path.abspath(__file__))
claude = os.path.join(os.path.expanduser("~"), ".claude")
target = os.path.join(claude, "forge")
# realpath: replacing a symlinked settings file (dotfiles) must update its target, not the link.
settings = os.path.realpath(os.path.join(claude, "settings.json"))

data = {}
if os.path.exists(settings):
    with open(settings, encoding="utf-8-sig") as fh:
        data = json.load(fh)  # invalid JSON stops here, before anything is written
    shutil.copy2(settings, settings + ".bak")
os.makedirs(target, exist_ok=True)
for name in ("gate.py", "forge_hook.py", "review.py"):
    shutil.copy2(os.path.join(source, name), os.path.join(target, name))

python = sys.executable.replace("\\", "/")
hook = os.path.join(target, "forge_hook.py").replace("\\", "/")


def ours(entry, mode):
    command = entry.get("command", "")
    return "/forge/forge_hook.py" in command.replace("\\", "/") and command.endswith(f" {mode}")


# SessionEnd hooks get 1.5 s in total unless one asks for more; 60 s is the ceiling.
for event, mode, timeout in (("SessionStart", "start", 300), ("Stop", "stop", 300), ("SessionEnd", "end", 60)):
    groups = data.setdefault("hooks", {}).setdefault(event, [])
    for group in list(groups):  # drop older registrations, e.g. from another Python path
        kept = [h for h in group.get("hooks", []) if not ours(h, mode)]
        if len(kept) != len(group.get("hooks", [])):
            if kept:
                group["hooks"] = kept
            else:
                groups.remove(group)
    groups.append({"hooks": [{"type": "command", "command": f'"{python}" "{hook}" {mode}', "timeout": timeout}]})

fd, temporary = tempfile.mkstemp(dir=os.path.dirname(settings), prefix="settings.", suffix=".tmp")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    if os.path.exists(settings):
        shutil.copymode(settings, temporary)
    os.replace(temporary, settings)
finally:
    if os.path.exists(temporary):
        os.remove(temporary)
print(f"Installed. Settings: {settings} (previous copy: settings.json.bak, if one existed)")
