from __future__ import annotations

import argparse
from collections import Counter
from getpass import getpass
from multiprocessing import freeze_support
from pathlib import Path
import sys
from time import sleep

from .domain import encode
from .store import Project


def main(argv=None):
    freeze_support()
    parser = argparse.ArgumentParser(prog="mcqdesk")
    commands = parser.add_subparsers(dest="command")
    for name in ("init", "status", "fixture", "import", "configure", "analyze"):
        command = commands.add_parser(name)
        command.add_argument("project", type=Path)
        if name == "fixture":
            command.add_argument("--fixtures", type=Path, default=Path("tests/fixtures"))
        elif name == "import":
            command.add_argument("book", type=Path)
            command.add_argument("banks", nargs="+", type=Path)
            command.add_argument("--prompt-book-password", action="store_true")
        elif name == "configure":
            options = command.add_mutually_exclusive_group(required=True)
            options.add_argument("--pack", type=Path)
            options.add_argument("--demo", action="store_true")
            options.add_argument("--loopback", type=int, nargs=3, metavar=("EMBED", "RERANK", "GENERATE"))
            command.add_argument("--groq", action="store_true", help="Use Groq to propose and verify with local retrieval (--pack required).")
            command.add_argument("--prompt-book-password", action="store_true", help="Refresh table layout for a previously imported locked PDF.")
        elif name == "analyze":
            command.add_argument("--seconds", type=float, default=3600)
    output = commands.add_parser("export")
    output.add_argument("project", type=Path)
    output.add_argument("directory", type=Path)
    output.add_argument("--formats", nargs="+", choices=("txt", "pdf", "docx", "json"), default=["txt", "pdf", "docx", "json"])
    gui = commands.add_parser("gui")
    gui.add_argument("project", nargs="?", type=Path)
    pack = commands.add_parser("verify-pack")
    pack.add_argument("manifest", type=Path)
    arguments = parser.parse_args(argv)
    try:
        if arguments.command in {None, "gui"}:
            from .gui import launch
            launch(getattr(arguments, "project", None))
            return 0
        if arguments.command == "verify-pack":
            from .local_models import ModelPack
            print(ModelPack.load(arguments.manifest).identity)
            return 0
        project = Project(arguments.project, create=arguments.command in {"init", "fixture"})
        if arguments.command == "export":
            from .export import export_project
            print(export_project(project, arguments.directory, formats=arguments.formats))
            return 0
        if arguments.command in {"fixture", "import", "configure", "analyze"}:
            from .workflow import configure, import_sources
            if arguments.command == "fixture":
                directory = arguments.fixtures
                if not directory.exists():
                    from .gui import fixture_folder
                    directory = fixture_folder()
                import_sources(project, directory / "synthetic_book.pdf",
                               [directory / f"split_bank.{ext}" for ext in ("pdf", "txt")])
                configure(project, demo=True)
            elif arguments.command == "import":
                password = getpass("Book PDF password: ") if arguments.prompt_book_password else None
                import_sources(project, arguments.book, arguments.banks, book_password=password,
                               on_progress=lambda message: print(message, file=sys.stderr))
            elif arguments.command == "configure":
                password = getpass("Book PDF password: ") if arguments.prompt_book_password else None
                configure(project, manifest=arguments.pack, demo=arguments.demo, ports=arguments.loopback,
                          groq=arguments.groq, book_password=password)
            else:
                from .worker import Runner
                runner = Runner(project, seconds=arguments.seconds).start()
                failed = False
                def messages():
                    nonlocal failed
                    for kind, item in runner.poll():
                        if kind in {"stage", "error"}:
                            print(item, file=sys.stderr)
                        if kind == "error":
                            failed = True
                try:
                    while runner.running:
                        messages()
                        sleep(.08)
                    messages()
                except KeyboardInterrupt:
                    runner.request_pause()
                finally:
                    runner.close(timeout=65)
                if runner.process.exitcode or failed:
                    return 1
        snapshot = project.snapshot(artifact_names=())
        print(encode({"projectId": snapshot.project_id, "revision": snapshot.revision,
                      "sources": [source.wire() for source in snapshot.documents],
                      "statuses": dict(Counter(item["status"] for item in snapshot.outcomes.values()))}))
    except (OSError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
