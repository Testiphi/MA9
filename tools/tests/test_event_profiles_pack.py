"""Event profiles are optional on pre-merge branches and mandatory when present."""
from zipfile import ZipFile

from tools.build_rule_pack import REPO_ROOT, build_rule_pack, collect_rule_payloads
from tools.prepare_android_bundle import phase2_data_files


def test_profiles_from_agent_sources_follow_the_selected_checkout(tmp_path):
    data = tmp_path / "data"
    sources = data / "sources"
    sources.mkdir(parents=True)
    (sources / "live_events.json").write_bytes((REPO_ROOT / "data/sources/live_events.json").read_bytes())
    key = "data/sources/event_profiles.json"
    target = "sources/event_profiles.json"
    assert key not in collect_rule_payloads(tmp_path)
    assert all(dst != target for _, dst in phase2_data_files(data))

    path = tmp_path / "agent/ma9_agent" / key
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"profiles":[]}')
    assert collect_rule_payloads(tmp_path)[key] == path.read_bytes()
    pairs = [(data / src).resolve() for src, dst in phase2_data_files(data) if dst == target]
    assert pairs == [path]

    archive = tmp_path / "bundle.ma9p"
    build_rule_pack(repo_root=tmp_path, pack_out=archive, out_dir=tmp_path, pack_version="0.3.13")
    with ZipFile(archive) as pack:
        assert pack.read(key) == path.read_bytes()
