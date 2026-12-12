"""只读回放本地样本，独立于任务调度和数据库。"""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from visual_agent.capabilities.perception import VISION_INSTALL_HINT

from .manifest import load_recording


def run_replay(args: argparse.Namespace) -> dict:
    try:
        from .runner import replay
    except ImportError as error:
        raise RuntimeError(VISION_INSTALL_HINT) from error

    if args.demo:
        from .demo import write_demo

        with TemporaryDirectory() as directory:
            recording = load_recording(write_demo(Path(directory)))
            return replay(recording, method=args.method, threshold=args.threshold)
    return replay(load_recording(args.manifest), method=args.method, threshold=args.threshold)
