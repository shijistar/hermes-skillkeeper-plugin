"""Load the plugin the way Hermes does, in an isolated interpreter.

Hermes imports ``__init__.py`` through ``spec_from_file_location`` and never puts
the plugin directory on ``sys.path``. ``python -I`` drops cwd and ``PYTHONPATH``,
so an accidental absolute import fails here even though pytest accepts it.

Usage: python -I tests/load_probe.py <plugin-root>
Prints one JSON line: {"hooks": [...], "commands": [...], "skills": [...]}.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

PARENT = "hermes_plugins"


class FakeContext:
    def __init__(self) -> None:
        self.hooks: list[str] = []
        self.commands: list[str] = []
        self.skills: list[str] = []
        self.sections: list[str] = []

    def register_hook(self, name: str, callback) -> None:
        assert callable(callback)
        self.hooks.append(name)

    def register_command(self, name: str, **kwargs) -> object:
        self.commands.append(name)
        return object()

    def register_skill(self, name: str, path, **kwargs) -> object:
        self.skills.append(name)
        return object()

    def register_system_prompt_section(self, section_id: str, content, **kwargs) -> object:
        assert callable(content)
        self.sections.append(section_id)
        return object()


def main() -> int:
    root = Path(sys.argv[1]).resolve()
    if PARENT not in sys.modules:
        parent = types.ModuleType(PARENT)
        parent.__path__ = []  # type: ignore[attr-defined]
        sys.modules[PARENT] = parent
    name = f"{PARENT}.skillkeeper"
    spec = importlib.util.spec_from_file_location(
        name, root / "__init__.py", submodule_search_locations=[str(root)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    module.__package__ = name
    module.__path__ = [str(root)]  # type: ignore[attr-defined]
    sys.modules[name] = module
    spec.loader.exec_module(module)
    ctx = FakeContext()
    module.register(ctx)
    print(json.dumps({"hooks": sorted(ctx.hooks), "commands": ctx.commands, "skills": ctx.skills, "sections": ctx.sections}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
