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

"""Tests for resuming legacy dataset conversion."""

import pytest
from convert_to_parquet import _convert, _output_path
from ord_schema import message_helpers, parquet
from ord_schema.proto import dataset_pb2

DATASET_ID = "ord_dataset-" + "0" * 32
REACTION_ID = "ord-" + "1" * 32


@pytest.fixture
def converted_dataset(tmp_path):
    dataset = dataset_pb2.Dataset(
        dataset_id=DATASET_ID,
        name="Synthetic dataset",
        description="Conversion fixture",
        reaction_ids=[REACTION_ID],
    )
    dataset.reactions.add(reaction_id=REACTION_ID).provenance.doi = "10.1000/old"
    out = _output_path(tmp_path, DATASET_ID)
    out.parent.mkdir(parents=True)
    src = out.with_suffix(".pb.gz")
    message_helpers.save_message(dataset, src)
    _convert(src, tmp_path, dry_run=False, claimed={})
    return dataset, src, out


@pytest.mark.parametrize("change", ["description", "reaction"])
@pytest.mark.parametrize("dry_run", [True, False])
def test_resume_rejects_stale_output(converted_dataset, tmp_path, change, dry_run):
    dataset, src, out = converted_dataset
    original = out.read_bytes()
    if change == "description":
        dataset.description = "Corrected description"
    else:
        dataset.reactions[0].provenance.doi = "10.1000/corrected"
    message_helpers.save_message(dataset, src)

    with pytest.raises(ValueError, match="differs from"):
        _convert(src, tmp_path, dry_run, {})

    assert out.read_bytes() == original


def test_resume_accepts_matching_output(converted_dataset, tmp_path):
    _, src, out = converted_dataset
    assert not parquet.DatasetView(out).reaction_ids
    result = _convert(src, tmp_path, dry_run=False, claimed={})
    assert result.startswith("skip (verified)")
