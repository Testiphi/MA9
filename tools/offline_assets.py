"""Locate untracked model fixtures in the primary checkout of a linked worktree."""
from pathlib import Path
import subprocess


def model_checkout(root: Path) -> Path:
    if (root / ".git").is_file() and not (root / "assets/resource/model/ocr/det.onnx").exists():
        common = subprocess.check_output(["git", "rev-parse", "--git-common-dir"], cwd=root, text=True)
        return (root / common.strip()).resolve().parent
    return root
