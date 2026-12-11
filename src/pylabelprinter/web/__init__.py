"""Optional web editor for native label templates."""


def main():
    try:
        from .label_web import main as run
    except ModuleNotFoundError as exc:
        if exc.name != "yaml":
            raise
        raise SystemExit("Install pylabelprinter[web] to use the web editor.") from None
    return run()
