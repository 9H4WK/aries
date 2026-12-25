import sys
from pathlib import Path

from adaptive import FILES, ROOT, first_paper_window


def main() -> None:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "config.yaml")
    if (ROOT / "adaptive/historical") in path.resolve().parents:
        raise SystemExit("Historical profiles are for offline replay only")
    for name, filename in FILES.items():
        if path.name == filename:
            if path.resolve() != (ROOT / filename).resolve():
                raise SystemExit(f"Use the adaptive profile at {ROOT / filename}")
            from adaptive.paper import main as paper_main

            return paper_main(["--bot", name, *sys.argv[2:]])

    from aries.config import load_config
    from aries.strategy import AriesBot

    config = load_config(path)
    if config.get("mode") == "paper":
        config.setdefault("timing", {})["paper_first_window"] = first_paper_window()
    bot = AriesBot(config)
    bot.run()


if __name__ == "__main__":
    main()
