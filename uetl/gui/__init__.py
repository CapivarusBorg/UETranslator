"""Graphical interface (pywebview)."""

__all__ = ["Api", "run"]


def __getattr__(name):
    # late import so the CLI stays light
    if name == "Api":
        from .api import Api

        return Api
    if name == "run":
        from .app import run

        return run
    raise AttributeError(name)
