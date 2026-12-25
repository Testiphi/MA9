"""Explicit repository notices copied verbatim into the two distribution formats."""
from hashlib import sha256
from pathlib import Path

FILES = ("LICENSE", "NOTICE", "LICENSES/MIT-MaaPracticeBoilerplate.txt")


def contents(root):
    root = Path(root).resolve()
    files = {}
    for name in FILES:
        path = root / name
        if not path.is_file() or path.resolve() != path or path.is_symlink():
            raise ValueError(f"missing or redirected notice: {name}")
        data = path.read_bytes()
        if not data.strip():
            raise ValueError(f"empty notice: {name}")
        files[name] = data
    return files


def stage(root, target):
    target = Path(target).resolve()
    files = contents(root)
    for name, data in files.items():
        dst = target / name
        if dst.resolve() != dst or dst.is_symlink():
            raise ValueError(f"redirected notice: {name}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
    return {name: sha256(data).hexdigest() for name, data in files.items()}, sum(map(len, files.values()))


def verify(root, portable=None, archive=None, metadata=None):
    files = contents(root)
    if portable is not None and files != contents(portable):
        raise ValueError("desktop notices do not match the repository")
    digests = {key: sha256(data).hexdigest() for key, data in files.items()}
    if archive is not None:
        if not metadata or metadata.get("notice_sha256") != digests:
            raise ValueError("APK notice hashes do not match")
        for name, data in files.items():
            if archive.read("assets/ma9_bundle/" + name) != data:
                raise ValueError(f"APK notice does not match: {name}")
    return digests
