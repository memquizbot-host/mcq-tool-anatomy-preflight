"""PyInstaller Windows entry point."""
from multiprocessing import freeze_support
from pathlib import Path
import argparse


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline-smoke", type=Path)
    parser.add_argument("--model-pack", type=Path)
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    if args.offline_smoke:
        if not args.model_pack or not 1 <= args.timeout <= 3600:
            parser.error("The smoke path requires a verified model pack and a positive timeout.")
        from mcqdesk.offline_smoke import run_smoke
        return run_smoke(args.offline_smoke, args.model_pack, args.timeout)
    from mcqdesk.gui import launch
    launch()
    return 0


if __name__ == "__main__":
    freeze_support()
    raise SystemExit(main())
