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

"""Tests for downloading the Hugging Face mirror."""

import sys
from pathlib import Path
from unittest.mock import Mock

import download_from_huggingface as download
import pytest
from huggingface_hub import DatasetInfo

ORIGINAL_SHA = "a" * 40
PARQUET = "data/00/ord_dataset-a.parquet"


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Mock:
    api = Mock()
    api.list_repo_files.return_value = ["README.md", PARQUET]
    api.dataset_info.return_value = DatasetInfo(
        id=download.HF_REPO_ID,
        sha=ORIGINAL_SHA,
        siblings=[{"rfilename": "README.md"}, {"rfilename": PARQUET}],
    )
    monkeypatch.setattr(download, "HfApi", lambda: api)
    return api


def test_download_uses_same_commit_as_match_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    hub: Mock,
) -> None:
    output = tmp_path / "mirror"
    monkeypatch.setattr(sys, "argv", ["download", "--output-dir", str(output)])

    def snapshot(*, revision: str, local_dir: str, **_: object) -> str:
        # The branch advanced after preflight. Only the original commit still
        # contains the matching file.
        if revision == ORIGINAL_SHA:
            path = Path(local_dir) / PARQUET
            path.parent.mkdir(parents=True)
            path.touch()
        return local_dir

    monkeypatch.setattr(download, "snapshot_download", snapshot)
    download.main()

    assert (output / PARQUET).exists()
    assert f"Downloaded 1 files from {download.HF_REPO_ID}@{ORIGINAL_SHA}" in (
        capsys.readouterr().out
    )
    hub.dataset_info.assert_called_once_with(
        download.HF_REPO_ID, revision="main", expand=["sha", "siblings"]
    )


def test_no_matches_stops_before_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: Mock
) -> None:
    output = tmp_path / "mirror"
    monkeypatch.setattr(
        sys,
        "argv",
        ["download", "--output-dir", str(output), "--allow-pattern", "data/*.pb.gz"],
    )
    snapshot = Mock()
    monkeypatch.setattr(download, "snapshot_download", snapshot)

    with pytest.raises(SystemExit, match=r"No files .* matched"):
        download.main()

    snapshot.assert_not_called()
    assert not output.exists()
