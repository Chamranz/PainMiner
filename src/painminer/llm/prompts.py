"""Versioned prompt files: prompts/<task>/<version>.md

Format:
    ---
    task: filter
    version: v1
    ---
    ## system
    ...
    ## user
    ... {{input}} ...
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from painminer.config import ROOT

SECTION_RE = re.compile(r"^## (system|user)\s*$", re.M)


@dataclass(frozen=True)
class Prompt:
    task: str
    version: str
    system: str
    user_template: str
    sha: str

    @property
    def ref(self) -> str:
        return f"{self.task}/{self.version}"

    def render(self, input_text: str) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": self.system},
            {"role": "user", "content": self.user_template.replace("{{input}}", input_text)},
        ]


def parse_prompt(text: str) -> Prompt:
    if not text.startswith("---"):
        raise ValueError("prompt file must start with YAML front matter")
    _, front, body = text.split("---", 2)
    meta = yaml.safe_load(front) or {}
    parts = SECTION_RE.split(body)
    sections = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    if "system" not in sections or "user" not in sections or "{{input}}" not in sections["user"]:
        raise ValueError("prompt needs '## system' and '## user' sections with {{input}}")
    return Prompt(task=meta["task"], version=str(meta["version"]), system=sections["system"],
                  user_template=sections["user"], sha=hashlib.sha256(text.encode()).hexdigest()[:12])


@lru_cache
def load_prompt(ref: str, prompts_dir: Path | None = None) -> Prompt:
    task, version = ref.split("/", 1)
    path = (prompts_dir or ROOT / "prompts") / task / f"{version}.md"
    prompt = parse_prompt(path.read_text(encoding="utf-8"))
    if prompt.task != task or prompt.version != version:
        raise ValueError(f"front matter of {path} does not match {ref}")
    return prompt
