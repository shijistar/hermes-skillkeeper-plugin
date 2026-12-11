"""Hermes registration for the skillkeeper plugin.

Hermes loads this file with a real ``__package__`` and does not add the plugin
directory to ``sys.path``, so every import stays relative.
"""


def register(ctx) -> None:
    from .skillkeeper.bootstrap import register as _register

    _register(ctx)
