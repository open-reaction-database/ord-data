# Copyright 2026 Open Reaction Database Project Authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tests for the Hugging Face mirror script."""

import csv
import sys
from pathlib import Path

import pytest
import upload_to_huggingface
from upload_to_huggingface import (
    HF_REPO_ID,
    USPTO_GRANTS_IDS,
    USPTO_MIT_SPLITS,
    DiffPlan,
    build_configs,
    parse_name_status,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_parse_name_status_added_and_modified_become_uploads() -> None:
    plan = parse_name_status("A\tdata/00/ord_dataset-a.parquet\nM\tREADME.md\n")
    assert plan.uploads == ["data/00/ord_dataset-a.parquet", "README.md"]
    assert plan.deletions == []


def test_parse_name_status_deletion_becomes_deletion() -> None:
    plan = parse_name_status("D\tdata/00/ord_dataset-a.parquet\n")
    assert plan.uploads == []
    assert plan.deletions == ["data/00/ord_dataset-a.parquet"]


def test_parse_name_status_rename_splits_into_delete_and_upload() -> None:
    """A rename must delete the old path, not just upload the new one.

    The mirror has no rename operation, so a rename that only uploaded the
    destination would leave the source orphaned on Hugging Face.
    """
    plan = parse_name_status("R100\tdata/00/old.parquet\tdata/11/new.parquet\n")
    assert plan.deletions == ["data/00/old.parquet"]
    assert plan.uploads == ["data/11/new.parquet"]


def test_parse_name_status_copy_uploads_destination_only() -> None:
    plan = parse_name_status("C75\tdata/00/src.parquet\tdata/11/dst.parquet\n")
    assert plan.uploads == ["data/11/dst.parquet"]
    assert plan.deletions == []


def test_parse_name_status_skips_blank_and_unrecognized_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = parse_name_status("\n  \nU\tdata/00/conflicted.parquet\n")
    assert plan.uploads == []
    assert plan.deletions == []
    assert "Skipping unrecognized status line" in capsys.readouterr().err


def _touch_dataset(repo_root: Path, dataset_id: str) -> str:
    """Creates an empty parquet file for ``dataset_id`` and returns its repo path."""
    shard = dataset_id.removeprefix("ord_dataset-")[:2]
    path = repo_root / "data" / shard / f"{dataset_id}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path.relative_to(repo_root).as_posix()


def test_build_configs_default_excludes_named_datasets(tmp_path: Path) -> None:
    plain = _touch_dataset(tmp_path, "ord_dataset-00005539a1e04c809a9a78647bea649c")
    for dataset_id in [*USPTO_GRANTS_IDS.values(), *USPTO_MIT_SPLITS.values()]:
        _touch_dataset(tmp_path, dataset_id)

    configs = build_configs(tmp_path)

    default = configs[0]
    assert default["config_name"] == "default"
    assert default["default"] is True
    assert default["data_files"] == [plain]


def test_build_configs_emits_named_uspto_configs(tmp_path: Path) -> None:
    grants = {
        year: _touch_dataset(tmp_path, dataset_id)
        for year, dataset_id in USPTO_GRANTS_IDS.items()
    }
    mit = {
        split: _touch_dataset(tmp_path, dataset_id)
        for split, dataset_id in USPTO_MIT_SPLITS.items()
    }

    by_name = {config["config_name"]: config for config in build_configs(tmp_path)}

    # Year order, not the path order the default config uses.
    assert by_name["uspto-grants"]["data_files"] == [
        grants[year] for year in sorted(grants)
    ]
    assert by_name["uspto-mit"]["data_files"] == [
        {"split": split, "path": mit[split]} for split in USPTO_MIT_SPLITS
    ]


def test_build_configs_omits_named_configs_when_datasets_absent(
    tmp_path: Path,
) -> None:
    """Partial coverage must not emit a config referencing a missing file."""
    _touch_dataset(tmp_path, "ord_dataset-00005539a1e04c809a9a78647bea649c")
    _touch_dataset(tmp_path, USPTO_GRANTS_IDS[1976])
    _touch_dataset(tmp_path, USPTO_MIT_SPLITS["train"])

    names = {config["config_name"] for config in build_configs(tmp_path)}

    assert "uspto-grants" not in names
    assert "uspto-mit" not in names


def test_uspto_grants_ids_match_retired_datasets() -> None:
    """The config's years are the datasets that replaced uspto-grants."""
    with (REPO_ROOT / "retired_datasets.csv").open(newline="") as handle:
        replacements = {
            row["replacement_name"]: row["replacement_dataset_id"]
            for row in csv.DictReader(handle)
            if row["retired_name"] == "uspto-grants"
        }
    assert replacements == {
        f"uspto-grants-{year}": dataset_id
        for year, dataset_id in USPTO_GRANTS_IDS.items()
    }


def test_build_configs_emits_one_config_per_dataset(tmp_path: Path) -> None:
    dataset_ids = [
        "ord_dataset-00005539a1e04c809a9a78647bea649c",
        "ord_dataset-11b3c3b41eda49e196ec983a65d3b2c0",
    ]
    paths = {
        dataset_id: _touch_dataset(tmp_path, dataset_id) for dataset_id in dataset_ids
    }

    by_name = {config["config_name"]: config for config in build_configs(tmp_path)}

    for dataset_id, path in paths.items():
        assert by_name[dataset_id]["data_files"] == [path]


def test_build_configs_on_empty_tree_yields_only_default(tmp_path: Path) -> None:
    configs = build_configs(tmp_path)
    assert configs == [{"config_name": "default", "default": True, "data_files": []}]


def _stub_mirror_inputs(
    monkeypatch: pytest.MonkeyPatch, repo_root: Path, *, logged_in: bool
) -> None:
    """Stubs the git, card, and credential inputs of main() for one upload."""
    resolved = "hf_jwt_test" if logged_in else None
    monkeypatch.setattr(
        upload_to_huggingface,
        "compute_plan",
        lambda base, head, repo_root: DiffPlan(uploads=["data/a.pb.gz"]),
    )
    monkeypatch.setattr(
        upload_to_huggingface,
        "compose_readme",
        lambda repo_root: "---\nlicense: cc-by-sa-4.0\n---\n\nbody\n",
    )
    monkeypatch.setattr(upload_to_huggingface, "get_token", lambda: resolved)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "upload_to_huggingface.py",
            "--base=base",
            "--head=head",
            f"--repo-root={repo_root}",
        ],
    )


def test_main_without_credentials_exits_before_lfs_pull(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stub_mirror_inputs(monkeypatch, tmp_path, logged_in=False)

    def fail_lfs_pull(paths: list[str], repo_root: Path) -> None:
        raise AssertionError("lfs_pull ran without credentials")

    monkeypatch.setattr(upload_to_huggingface, "lfs_pull", fail_lfs_pull)

    with pytest.raises(SystemExit, match=r"^No Hugging Face credentials"):
        upload_to_huggingface.main()


def test_main_leaves_token_resolution_to_hfapi(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stub_mirror_inputs(monkeypatch, tmp_path, logged_in=True)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.pb.gz").write_bytes(b"dataset")
    monkeypatch.setattr(
        upload_to_huggingface, "lfs_pull", lambda paths, repo_root: None
    )
    constructor_kwargs: list[dict] = []
    commits: list[dict] = []

    class FakeHfApi:
        def __init__(self, **kwargs) -> None:
            constructor_kwargs.append(kwargs)

        def create_commit(self, **kwargs) -> None:
            commits.append(kwargs)

    monkeypatch.setattr(upload_to_huggingface, "HfApi", FakeHfApi)

    upload_to_huggingface.main()

    # No token argument, so each request re-resolves one and an expiring OIDC
    # token is re-exchanged.
    assert constructor_kwargs == [{}]
    assert len(commits) == 1
    assert commits[0]["repo_id"] == HF_REPO_ID
    assert commits[0]["repo_type"] == "dataset"
    assert [op.path_in_repo for op in commits[0]["operations"]] == [
        "data/a.pb.gz",
        "README.md",
    ]
