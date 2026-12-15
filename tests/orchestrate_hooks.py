"""orchestrate のフックのテストの土台。会話記録の行を作る関数と、フックを流す TestCase を持つ。

GitHub には繋がず、PATH の先頭に置いた偽の gh が、PR と Issue の状態を書いた JSON を読んで GraphQL の応答を返す。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / "ansible/roles/claude/files/hooks"
CALL = (
    "<command-message>orchestrate</command-message>\n<command-name>/orchestrate</command-name>\n"
    "<command-args>作業を続けて</command-args>"
)
SESSION = "s1"

FAKE_GH = """#!{python}
import json, os, re, sys
here = os.path.dirname(os.path.abspath(__file__))
query = sys.argv[-1]
with open(os.path.join(here, "calls"), "a") as f:
    f.write(query + "\\n")
with open(os.path.join(here, "states.json")) as f:
    states = json.load(f)
if states is None:
    sys.exit("error connecting to api.github.com")
found = re.findall(r'(\\w+): repository\\(owner: "([^"]+)", name: "([^"]+)"\\) {{ issueOrPullRequest\\(number: (\\d+)\\)', query)
data = {{}}
for alias, owner, repo, number in found:
    state = states.get(f"{{owner}}/{{repo}}#{{number}}")
    node = None
    if isinstance(state, str):
        node = {{"state": state.replace("DRAFT", "OPEN"), "isDraft": state == "DRAFT", "title": "PR の題"}}
    elif state:
        parent = state.get("parent")
        node = {{"state": state["state"], "title": "Issue の題", "parent": parent and {{
            "number": int(parent.split("#")[1]), "repository": {{"nameWithOwner": parent.split("#")[0]}}}}}}
        node["comments"] = {{"nodes": [{{"body": body}} for body in state.get("comments", [])]}}
    data[alias] = {{"issueOrPullRequest": node}} if node else None
print(json.dumps({{"data": data}}))
sys.exit(None in data.values())
"""
# gh pr create が URL の後に出す案内。URL が行の途中にある。
HINT = "hint: to wait for this pull request, run:\n    gh event listen --resource {url} --event closed"


def url(pr):
    return f"https://github.com/{pr.replace('#', '/pull/')}"


def issue_url(issue):
    return f"https://github.com/{issue.replace('#', '/issues/')}"


def user(content):
    message = {"role": "user", "content": content}
    return {"type": "user", "isSidechain": False, "origin": {"kind": "human"}, "cwd": "/work/app", "message": message}


def tool(name, given, tool_use_id="toolu_1"):
    block = {"type": "tool_use", "id": tool_use_id, "name": name, "input": given}
    return {"type": "assistant", "isSidechain": False, "message": {"role": "assistant", "content": [block]}}


def bash(command):
    return tool("Bash", {"command": command})


def says(text):
    """モデルの応答の行。"""
    message = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return {"type": "assistant", "isSidechain": False, "message": message}


def queued(text, kind="human"):
    """作業の途中に届いた発言の行。"""
    attachment = {"type": "queued_command", "prompt": text, "commandMode": "prompt", "origin": {"kind": kind}}
    return {"type": "attachment", "isSidechain": False, "attachment": attachment}


def result(text, tool_use_id="toolu_1"):
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": text}
    return {"type": "user", "isSidechain": False, "message": {"role": "user", "content": [block]}}


def created(*prs, command="gh pr create --fill"):
    """1 回の Bash で PR を作った呼び出しと結果の行。"""
    return bash(command), result("\n".join(f"{url(pr)}\n{HINT.format(url=url(pr))}" for pr in prs))


def opened(issue):
    """Issue を立てた呼び出しと結果の行。"""
    return bash("gh issue create --title t --body-file b.md"), result(issue_url(issue))


def claimed(issue, add="--add-label"):
    """着手の目印を付けた（外した）呼び出しと結果の行。"""
    repo, number = issue.split("#")
    command = f"R={repo}; gh issue edit {number} --repo $R {add} agent:doing"
    return bash(command), result(issue_url(issue))


def answered(question, answer, *options):
    """AskUserQuestion の問いと、選ばれた答えの行。"""
    questions = [{"question": question, "options": [{"label": o, "description": ""} for o in options or (answer,)]}]
    entry = result("Your questions have been answered")
    entry["toolUseResult"] = {"questions": questions, "answers": {question: answer}}
    return tool("AskUserQuestion", {"questions": questions}), entry


def working(note="進行中", session=SESSION, **extra):
    """状況のコメントを付けた、開いている Issue。"""
    return {
        "state": "OPEN",
        "comments": [f"状況: セッション `{session}` 更新 2026-01-01 10:00\n- 状態: {note}"],
        **extra,
    }


def agents(*ids, status="running"):
    return [{"id": i, "type": "subagent", "status": status, "description": "", "agent_type": "claude"} for i in ids]


class HookTest(unittest.TestCase):
    hook = ""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.transcript = Path(self.dir.name) / "transcript.jsonl"
        self.transcript.touch()
        self.bin = Path(self.dir.name) / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text(FAKE_GH.format(python=sys.executable), encoding="utf-8")
        gh.chmod(0o755)
        self.github({})

    def github(self, states):
        """GitHub が返す状態。文字列なら PR、dict なら Issue。None なら gh が失敗する。"""
        (self.bin / "states.json").write_text(json.dumps(states), encoding="utf-8")

    def gh_calls(self):
        calls = self.bin / "calls"
        return calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []

    def add(self, *entries):
        with self.transcript.open("a", encoding="utf-8") as f:
            for entry in entries:
                f.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")

    def env(self):
        return {
            **os.environ,
            "TMPDIR": self.dir.name,
            "HOME": self.dir.name,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
        }

    def run_process(self, event, **extra):
        payload = {
            "session_id": SESSION,
            "transcript_path": str(self.transcript),
            "cwd": "/work/app",
            "hook_event_name": event,
            **extra,
        }
        return subprocess.run(
            [sys.executable, str(HOOKS / self.hook)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
            env=self.env(),
        )
