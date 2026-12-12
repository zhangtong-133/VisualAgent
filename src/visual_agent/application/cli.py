import argparse
from importlib.metadata import version


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="visual-agent", description="Visual Agent Runtime 工程入口"
    )
    parser.add_argument("--version", action="version", version=version("visual-agent"))
    parser.parse_args()
    parser.print_help()
