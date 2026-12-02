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

"""Check dry-run output in a fresh Python process."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("script", "options", "preview"),
    [
        ("convert_to_parquet.py", [], "Nothing to convert"),
        (
            "normalize_dates.py",
            ["--email", "test@example.com", "--username", "test"],
            "would rewrite 0 values",
        ),
    ],
)
def test_dry_run_prints_summary(tmp_path, script, options, preview):
    (tmp_path / "data").mkdir()
    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name(script)),
            "--repo-root",
            str(tmp_path),
            "--dry-run",
            *options,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert preview in result.stderr
