# Copyright 2020 Open Reaction Database Project Authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Tests for the submission processing script."""

import logging
import os
import pathlib
import shutil
import subprocess
import types

import process_dataset
import pytest
from ord_schema import message_helpers, parquet, validations
from ord_schema.logging import get_logger
from ord_schema.proto import dataset_pb2, reaction_pb2
from rdkit import RDLogger

logger = get_logger(__name__)


class _FakeComment:
    """Stands in for a PyGithub IssueComment."""

    def __init__(self, body: str, user_type: str = "Bot"):
        self.body = body
        self.user = types.SimpleNamespace(type=user_type)
        self.edited = False

    def edit(self, body: str) -> None:
        self.body = body
        self.edited = True


class _FakeIssue:
    """Stands in for a PyGithub Issue, recording the comments written to it."""

    def __init__(self, comments: list[_FakeComment] | None = None):
        self.comments = comments or []
        self.created: list[str] = []

    def get_comments(self) -> list[_FakeComment]:
        return list(self.comments)

    def create_comment(self, body: str) -> _FakeComment:
        self.created.append(body)
        comment = _FakeComment(body)
        self.comments.append(comment)
        return comment


def _submit_without_reaction_ids(test_subdirectory: str) -> None:
    """Stages a valid new dataset whose reactions have no IDs yet."""
    reaction = reaction_pb2.Reaction()
    component = reaction.inputs["ethylamine"].components.add()
    component.identifiers.add(type="SMILES", value="CCN")
    component.is_limiting = True
    component.amount.moles.value = 2
    component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
    reaction.outcomes.add().conversion.value = 25
    reaction.provenance.record_created.time.value = "2020-01-01"
    reaction.provenance.record_created.person.username = "test"
    reaction.provenance.record_created.person.email = "test@example.com"
    dataset = dataset_pb2.Dataset(
        name="test", description="test", reactions=[reaction, reaction]
    )
    message_helpers.save_message(
        dataset, pathlib.Path(test_subdirectory) / "test.pbtxt"
    )


class TestProcessDataset:
    @pytest.fixture
    def setup(self, tmp_path) -> tuple[str, str]:
        # Suppress RDKit warnings to clean up the test output.
        RDLogger.logger().setLevel(RDLogger.CRITICAL)
        reaction1 = reaction_pb2.Reaction()
        dummy_input = reaction1.inputs["dummy_input"]
        dummy_component = dummy_input.components.add()
        dummy_component.identifiers.add(type="CUSTOM")
        dummy_component.identifiers[0].details = "custom_identifier"
        dummy_component.identifiers[0].value = "custom_value"
        dummy_component.is_limiting = True
        dummy_component.amount.mass.value = 1
        dummy_component.amount.mass.units = reaction_pb2.Mass.GRAM
        reaction1.outcomes.add().conversion.value = 75
        reaction1.provenance.record_created.time.value = "2020-01-01"
        reaction1.provenance.record_created.person.username = "test"
        reaction1.provenance.record_created.person.email = "test@example.com"
        dataset1 = dataset_pb2.Dataset(
            name="test1",
            description="test1",
            dataset_id="ord_dataset-00000000000000000000000000000000",
            reactions=[reaction1],
        )
        dataset1_filename = (tmp_path / "dataset1.pbtxt").as_posix()
        message_helpers.save_message(dataset1, dataset1_filename)
        # reaction2 is empty.
        reaction2 = reaction_pb2.Reaction()
        dataset2 = dataset_pb2.Dataset(
            name="test2", description="test2", reactions=[reaction1, reaction2]
        )
        dataset2_filename = (tmp_path / "dataset2.pb").as_posix()
        message_helpers.save_message(dataset2, dataset2_filename)
        return dataset1_filename, dataset2_filename

    def test_main_with_input_pattern(self, setup):
        dataset1_filename, _ = setup
        argv = ["--input_pattern", dataset1_filename, "--base", "main"]
        process_dataset.main(process_dataset.parse_args(argv))

    def test_main_with_input_file(self, setup, tmp_path):
        dataset1_filename, _ = setup
        input_file = (tmp_path / "input_file.txt").as_posix()
        with pathlib.Path(input_file).open("w") as f:
            f.write(f"A\t{dataset1_filename}\n")
        argv = ["--input_file", input_file, "--base", "main"]
        process_dataset.main(process_dataset.parse_args(argv))

    def test_main_with_validation_errors(self, setup):
        _, dataset2_filename = setup
        argv = ["--input_pattern", dataset2_filename, "--write_errors"]
        with pytest.raises(
            validations.ValidationError, match="validation encountered errors"
        ):
            process_dataset.main(process_dataset.parse_args(argv))
        error_filename = f"{dataset2_filename}.error"
        assert pathlib.Path(error_filename).exists()
        expected_output = [
            "Reaction: Reactions should have at least 1 reaction input\n",
            "Reaction: Reactions should have at least 1 reaction outcome\n",
            "Reaction: Reaction requires provenance\n",
        ]
        with pathlib.Path(error_filename).open() as f:
            assert f.readlines() == expected_output

    def test_every_invalid_input_is_reported(self, setup, tmp_path):
        # Stopping at the first bad file makes a contributor fix, push, and
        # wait once per file to discover the rest; ord-data#265 arrived with
        # two datasets and only the first was ever validated.
        _, dataset2_filename = setup
        second_bad = (tmp_path / "dataset3.pbtxt").as_posix()
        message_helpers.save_message(
            dataset_pb2.Dataset(
                name="test3", description="test3", reactions=[reaction_pb2.Reaction()]
            ),
            second_bad,
        )
        argv = ["--input_pattern", (tmp_path / "*.pb*").as_posix()]
        with pytest.raises(validations.ValidationError) as excinfo:
            process_dataset.main(process_dataset.parse_args(argv))
        message = str(excinfo.value)
        assert pathlib.Path(dataset2_filename).name in message
        assert pathlib.Path(second_bad).name in message
        assert "in 2 of" in message

    def test_main_with_updates(self, setup):
        dataset1_filename, _ = setup
        dirname = str(pathlib.Path(dataset1_filename).parent)
        argv = [
            "--input_pattern",
            dataset1_filename,
            "--root",
            dirname,
            "--base",
            "main",
            "--update",
        ]
        process_dataset.main(process_dataset.parse_args(argv))
        expected_output = (
            pathlib.Path(dirname)
            / "data"
            / "00"
            / "ord_dataset-00000000000000000000000000000000.parquet"
        )
        assert expected_output.exists()
        dataset = parquet.load_dataset(expected_output)
        assert len(dataset.reactions) == 1
        assert dataset.reactions[0].reaction_id.startswith("ord-")


class TestProcessParquetDataset:
    """Parquet input/output flows: load via DatasetView, streaming update."""

    @pytest.fixture
    def parquet_dataset_filename(self, tmp_path) -> str:
        RDLogger.logger().setLevel(RDLogger.CRITICAL)
        reaction = reaction_pb2.Reaction()
        component = reaction.inputs["x"].components.add()
        component.identifiers.add(type="CUSTOM", details="custom_identifier", value="v")
        component.is_limiting = True
        component.amount.mass.value = 1
        component.amount.mass.units = reaction_pb2.Mass.GRAM
        reaction.outcomes.add().conversion.value = 75
        reaction.provenance.record_created.time.value = "2020-01-01"
        reaction.provenance.record_created.person.username = "test"
        reaction.provenance.record_created.person.email = "test@example.com"
        dataset = dataset_pb2.Dataset(
            name="parquet_test",
            description="parquet_test",
            dataset_id="ord_dataset-00000000000000000000000000000000",
            reactions=[reaction],
        )
        filename = (tmp_path / "ds.parquet").as_posix()
        parquet.save_dataset(dataset, filename)
        return filename

    def test_main_with_parquet_input(self, parquet_dataset_filename):
        # No --update: loads via DatasetView, runs validation + size check.
        argv = ["--input_pattern", parquet_dataset_filename]
        process_dataset.main(process_dataset.parse_args(argv))

    def test_main_with_streaming_update(self, parquet_dataset_filename, tmp_path):
        argv = [
            "--input_pattern",
            parquet_dataset_filename,
            "--root",
            tmp_path.as_posix(),
            "--update",
            "--output_format",
            ".parquet",
        ]
        process_dataset.main(process_dataset.parse_args(argv))
        expected_output = str(
            pathlib.Path(tmp_path.as_posix())
            / "data"
            / "00"
            / "ord_dataset-00000000000000000000000000000000.parquet"
        )
        assert pathlib.Path(expected_output).exists()
        # Atomic-rename guarantee: the .tmp sibling must not be left behind.
        assert not pathlib.Path(expected_output + ".tmp").exists()
        result = parquet.load_dataset(expected_output)
        assert len(result.reactions) == 1
        assert result.reactions[0].reaction_id.startswith("ord-")
        # Streaming path exercises apply_reaction_updates → record_modified.
        assert len(result.reactions[0].provenance.record_modified) == 1

    def test_streaming_update_cleans_up_temp_on_validation_failure(self, tmp_path):
        # Reaction is missing required provenance, so the post-stream validation
        # (which runs with require_provenance=True) will raise. The .tmp file
        # written during streaming must be cleaned up.
        reaction = reaction_pb2.Reaction()
        component = reaction.inputs["x"].components.add()
        component.identifiers.add(type="CUSTOM", details="custom_identifier", value="v")
        component.is_limiting = True
        component.amount.mass.value = 1
        component.amount.mass.units = reaction_pb2.Mass.GRAM
        reaction.outcomes.add().conversion.value = 75
        # Note: no provenance.record_created → fails require_provenance=True.
        dataset = dataset_pb2.Dataset(
            name="bad",
            description="bad",
            dataset_id="ord_dataset-00000000000000000000000000000000",
            reactions=[reaction],
        )
        filename = (tmp_path / "bad.parquet").as_posix()
        parquet.save_dataset(dataset, filename)
        argv = [
            "--input_pattern",
            filename,
            "--root",
            tmp_path.as_posix(),
            # Skip the pre-update validation so we hit the post-stream path.
            "--no-validate",
            "--update",
            "--output_format",
            ".parquet",
        ]
        with pytest.raises(validations.ValidationError):
            process_dataset.main(process_dataset.parse_args(argv))
        expected_output = str(
            pathlib.Path(tmp_path.as_posix())
            / "data"
            / "00"
            / "ord_dataset-00000000000000000000000000000000.parquet"
        )
        assert not pathlib.Path(expected_output + ".tmp").exists()
        assert not pathlib.Path(expected_output).exists()

    def test_main_with_parquet_input_pbgz_output(
        self, parquet_dataset_filename, tmp_path
    ):
        # Parquet input + non-parquet output falls back to in-memory materialize.
        argv = [
            "--input_pattern",
            parquet_dataset_filename,
            "--root",
            tmp_path.as_posix(),
            "--update",
            "--output_format",
            ".pb.gz",
        ]
        process_dataset.main(process_dataset.parse_args(argv))
        expected_output = (
            pathlib.Path(tmp_path.as_posix())
            / "data"
            / "00"
            / "ord_dataset-00000000000000000000000000000000.pb.gz"
        )
        assert expected_output.exists()
        result = message_helpers.load_message(expected_output, dataset_pb2.Dataset)
        assert len(result.reactions) == 1
        assert result.reactions[0].reaction_id.startswith("ord-")


class TestSubmissionWorkflow:
    """Test suite for the ORD submission workflow.

    setUp() starts each test with a clean git environment containing some data. To
    create a new test, you should made a modification to the git repo (e.g. adding a new
    dataset or editing an existing one) and call self._run() to commit the changes and
    run process_datasets.py.
    """

    _DEFAULT_BRANCH = "main"

    @pytest.fixture
    def setup(self, tmp_path) -> tuple[str, str]:
        test_subdirectory = tmp_path.as_posix()
        os.chdir(test_subdirectory)
        subprocess.run(["git", "init", "-b", self._DEFAULT_BRANCH], check=True)
        subprocess.run(
            ["git", "config", "--local", "user.email", "test@ord-schema"], check=True
        )
        subprocess.run(
            ["git", "config", "--local", "user.name", "Test Runner"], check=True
        )
        # Add some initial data.
        reaction = reaction_pb2.Reaction()
        methylamine = reaction.inputs["methylamine"]
        component = methylamine.components.add()
        component.identifiers.add(type="SMILES", value="CN")
        component.is_limiting = True
        component.amount.moles.value = 1
        component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
        reaction.outcomes.add().conversion.value = 75
        reaction.provenance.record_created.time.value = "2020-01-01"
        reaction.provenance.record_created.person.username = "test"
        reaction.provenance.record_created.person.email = "test@example.com"
        reaction.reaction_id = "ord-10aed8b5dffe41fab09f5b2cc9c58ad9"
        dataset_id = "ord_dataset-64b14868c5cd46dd8e75560fd3589a6b"
        dataset = dataset_pb2.Dataset(
            name="test", description="test", reactions=[reaction], dataset_id=dataset_id
        )
        # Make sure the initial dataset is valid.
        validations.validate_message(dataset)
        (pathlib.Path("data") / "64").mkdir(parents=True)
        dataset_filename = str(
            pathlib.Path(test_subdirectory) / "data" / "64" / f"{dataset_id}.pb.gz"
        )
        message_helpers.save_message(dataset, dataset_filename)
        subprocess.run(["git", "add", "data"], check=True)
        subprocess.run(["git", "commit", "-m", "Initial commit"], check=True)
        # Use a new branch for tests.
        subprocess.run(["git", "checkout", "-b", "test"], check=True)
        return test_subdirectory, dataset_filename

    def _run(self, test_subdirectory: str, extra_argv: list[str] | None = None):
        """Runs process_dataset.main().

        Args:
            test_subdirectory: Directory containing test inputs/outputs.
            extra_argv: Extra arguments.

        Returns:
            added: Set of added reaction IDs.
            removed: Set of deleted reaction IDs.
            changed: Set of changed reaction IDs.
            filenames: List of .pb filenames in the updated database.
        """
        # These commands will fail if there are no files to match for a given
        # pattern, so run them separately to make sure we pick up changes.
        for pattern in (
            "*.pb*",
            "data/*/*.pb*",
            # .binpb/.txtpb have no ".pb" substring, so *.pb* does not cover them.
            "*.binpb*",
            "*.txtpb*",
            "*.parquet",
            "data/*/*.parquet",
        ):
            try:
                subprocess.run(["git", "add", pattern], check=True)
            except subprocess.CalledProcessError as error:
                logger.info(error)
        changed = subprocess.run(
            ["git", "diff", "--name-status", self._DEFAULT_BRANCH],
            check=True,
            capture_output=True,
            text=True,
        )
        with pathlib.Path("changed.txt").open("w") as f:
            f.write(changed.stdout)
        logger.info(f"Changed files:\n{changed.stdout}")
        subprocess.run(["git", "commit", "-m", "Submission"], check=True)
        argv = [
            "--input_file",
            "changed.txt",
            "--update",
            "--cleanup",
            "--base",
            "main",
        ]
        if extra_argv:
            argv.extend(extra_argv)
        added, removed, changed = process_dataset.run(process_dataset.parse_args(argv))
        filenames = [
            str(path) for path in pathlib.Path(test_subdirectory).rglob("*.pb*")
        ]
        filenames += [
            str(path) for path in pathlib.Path(test_subdirectory).rglob("*.parquet")
        ]
        return added, removed, changed, filenames

    def test_add_dataset(self, setup):
        test_subdirectory, dataset_filename = setup
        reaction = reaction_pb2.Reaction()
        ethylamine = reaction.inputs["ethylamine"]
        component = ethylamine.components.add()
        component.identifiers.add(type="SMILES", value="CCN")
        component.is_limiting = True
        component.amount.moles.value = 2
        component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
        reaction.outcomes.add().conversion.value = 25
        reaction.provenance.record_created.time.value = "2020-01-01"
        reaction.provenance.record_created.person.username = "test"
        reaction.provenance.record_created.person.email = "test@example.com"
        reaction.reaction_id = "test"
        dataset = dataset_pb2.Dataset(
            name="test", description="test", reactions=[reaction]
        )
        this_dataset_filename = pathlib.Path(test_subdirectory) / "test.pbtxt"
        message_helpers.save_message(dataset, this_dataset_filename)
        added, removed, changed, filenames = self._run(test_subdirectory)
        assert not removed
        assert not changed
        assert len(filenames) == 2
        assert not this_dataset_filename.exists()
        # Check for assignment of dataset and reaction IDs.
        filenames.pop(filenames.index(dataset_filename))
        assert len(filenames) == 1
        dataset = parquet.load_dataset(filenames[0])
        assert dataset.dataset_id
        assert len(dataset.reactions) == 1
        # "test" is not a canonical ID, so the update replaces it, and the change
        # summary counts the ID that lands.
        assert dataset.reactions[0].reaction_id.startswith("ord-")
        assert added == {dataset.reactions[0].reaction_id}
        # Submissions are normalized to the canonical on-disk format.
        assert filenames[0].endswith(".parquet")

    @pytest.mark.parametrize("suffix", [".binpb", ".txtpb"])
    def test_add_dataset_with_protobuf_canonical_suffix(self, setup, suffix):
        # A submission staged at the repository root using protobuf.dev's
        # canonical suffixes, as in ord-data#265.
        test_subdirectory, dataset_filename = setup
        reaction = reaction_pb2.Reaction()
        ethylamine = reaction.inputs["ethylamine"]
        component = ethylamine.components.add()
        component.identifiers.add(type="SMILES", value="CCN")
        component.is_limiting = True
        component.amount.moles.value = 2
        component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
        reaction.outcomes.add().conversion.value = 25
        reaction.provenance.record_created.time.value = "2020-01-01"
        reaction.provenance.record_created.person.username = "test"
        reaction.provenance.record_created.person.email = "test@example.com"
        reaction.reaction_id = "test"
        dataset = dataset_pb2.Dataset(
            name="test", description="test", reactions=[reaction]
        )
        this_dataset_filename = pathlib.Path(test_subdirectory) / f"test{suffix}"
        message_helpers.save_message(dataset, this_dataset_filename)
        added, removed, changed, filenames = self._run(test_subdirectory)
        assert not removed
        assert not changed
        # The submission is rewritten into data/ and the root input is gone.
        assert not this_dataset_filename.exists()
        assert len(filenames) == 2
        filenames.pop(filenames.index(dataset_filename))
        written = parquet.load_dataset(filenames[0])
        assert written.dataset_id
        assert len(written.reactions) == 1
        assert added == {written.reactions[0].reaction_id}
        # Submissions are normalized to the canonical on-disk format.
        assert filenames[0].endswith(".parquet")

    def test_add_parquet_dataset_with_cleanup(self, setup):
        # Exercises --cleanup + .parquet input + .parquet output: the
        # streaming pass must read input *before* cleanup runs `git mv`.
        test_subdirectory, _dataset_filename = setup
        reaction = reaction_pb2.Reaction()
        ethylamine = reaction.inputs["ethylamine"]
        component = ethylamine.components.add()
        component.identifiers.add(type="SMILES", value="CCN")
        component.is_limiting = True
        component.amount.moles.value = 2
        component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
        reaction.outcomes.add().conversion.value = 25
        reaction.provenance.record_created.time.value = "2020-01-01"
        reaction.provenance.record_created.person.username = "test"
        reaction.provenance.record_created.person.email = "test@example.com"
        reaction.reaction_id = "test"
        dataset = dataset_pb2.Dataset(
            name="test", description="test", reactions=[reaction]
        )
        this_dataset_filename = pathlib.Path(test_subdirectory) / "test.parquet"
        parquet.save_dataset(dataset, this_dataset_filename)
        added, removed, changed, filenames = self._run(
            test_subdirectory, ["--output_format", ".parquet"]
        )
        assert not removed
        assert not changed
        # cleanup ran (input no longer at top level); atomic publish completed.
        assert not this_dataset_filename.exists()
        parquet_files = [f for f in filenames if f.endswith(".parquet")]
        assert len(parquet_files) == 1
        assert not pathlib.Path(parquet_files[0] + ".tmp").exists()
        result = parquet.load_dataset(parquet_files[0])
        assert result.dataset_id.startswith("ord_dataset-")
        assert len(result.reactions) == 1
        assert result.reactions[0].reaction_id.startswith("ord-")
        assert added == {result.reactions[0].reaction_id}

    def test_add_sharded_dataset(self, setup):
        test_subdirectory, dataset_filename = setup
        reaction = reaction_pb2.Reaction()
        ethylamine = reaction.inputs["ethylamine"]
        component = ethylamine.components.add()
        component.identifiers.add(type="SMILES", value="CCN")
        component.is_limiting = True
        component.amount.moles.value = 2
        component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
        reaction.outcomes.add().conversion.value = 25
        reaction.provenance.record_created.time.value = "2020-01-02"
        reaction.provenance.record_created.person.username = "test2"
        reaction.provenance.record_created.person.email = "test2@example.com"
        reaction.reaction_id = "test1"
        dataset1 = dataset_pb2.Dataset(
            name="test1", description="test1", reactions=[reaction]
        )
        dataset1_filename = pathlib.Path(test_subdirectory) / "test1.pbtxt"
        message_helpers.save_message(dataset1, dataset1_filename)
        reaction.provenance.record_created.time.value = "2020-01-03"
        reaction.provenance.record_created.person.username = "test3"
        reaction.provenance.record_created.person.email = "test3@example.com"
        reaction.reaction_id = "test2"
        dataset2 = dataset_pb2.Dataset(
            name="test2", description="test2", reactions=[reaction]
        )
        dataset2_filename = pathlib.Path(test_subdirectory) / "test2.pbtxt"
        message_helpers.save_message(dataset2, dataset2_filename)
        added, removed, changed, filenames = self._run(test_subdirectory)
        assert not removed
        assert not changed
        assert len(filenames) == 3
        filenames.pop(filenames.index(dataset_filename))
        assert len(filenames) == 2
        written_ids = set()
        for filename in filenames:
            dataset = parquet.load_dataset(filename)
            assert len(dataset.reactions) == 1
            written_ids.add(dataset.reactions[0].reaction_id)
        assert len(written_ids) == 2
        assert added == written_ids
        assert not dataset1_filename.exists()
        assert not dataset2_filename.exists()

    def test_add_dataset_with_existing_reaction_ids(self, setup):
        test_subdirectory, dataset_filename = setup
        reaction = reaction_pb2.Reaction()
        ethylamine = reaction.inputs["ethylamine"]
        component = ethylamine.components.add()
        component.identifiers.add(type="SMILES", value="CCN")
        component.is_limiting = True
        component.amount.moles.value = 2
        component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
        reaction.outcomes.add().conversion.value = 25
        reaction_id = "ord-10aed8b5dffe41fab09f5b2cc9c58ad9"
        reaction.reaction_id = reaction_id
        reaction.provenance.record_created.time.value = "2020-01-01"
        reaction.provenance.record_created.person.username = "test"
        reaction.provenance.record_created.person.email = "test@example.com"
        dataset = dataset_pb2.Dataset(
            name="test", description="test", reactions=[reaction]
        )
        this_dataset_filename = pathlib.Path(test_subdirectory) / "test.pbtxt"
        message_helpers.save_message(dataset, this_dataset_filename)
        added, removed, changed, filenames = self._run(test_subdirectory)
        assert added == {"ord-10aed8b5dffe41fab09f5b2cc9c58ad9"}
        assert not removed
        assert not changed
        assert len(filenames) == 2
        assert not this_dataset_filename.exists()
        filenames.pop(filenames.index(dataset_filename))
        assert len(filenames) == 1
        dataset = parquet.load_dataset(filenames[0])
        # Check that existing record IDs for added datasets are not overridden.
        assert dataset.reactions[0].reaction_id == reaction_id
        assert len(dataset.reactions[0].provenance.record_modified) == 0

    @pytest.fixture
    def pull_request(self, monkeypatch) -> _FakeIssue:
        """Routes the change summary to a fake pull request."""
        issue = _FakeIssue()
        repo = types.SimpleNamespace(get_issue=lambda number: issue)
        client = types.SimpleNamespace(get_repo=lambda name: repo)
        monkeypatch.setattr(process_dataset.github, "Github", lambda token: client)
        monkeypatch.setenv("GITHUB_REPOSITORY", "Open-Reaction-Database/ord-data")
        return issue

    def test_add_dataset_without_reaction_ids(self, setup):
        # Submissions arrive without reaction IDs, so the reactions they add are
        # only countable by the IDs the update assigns.
        test_subdirectory, dataset_filename = setup
        _submit_without_reaction_ids(test_subdirectory)
        added, removed, changed, filenames = self._run(test_subdirectory)
        filenames.pop(filenames.index(dataset_filename))
        written = parquet.load_dataset(filenames[0])
        assert len(added) == 2
        assert added == {reaction.reaction_id for reaction in written.reactions}
        assert not removed
        assert not changed

    def test_change_summary_names_the_written_dataset(self, setup, pull_request):
        test_subdirectory, dataset_filename = setup
        _submit_without_reaction_ids(test_subdirectory)
        _, _, _, filenames = self._run(
            test_subdirectory, ["--issue", "1", "--token", "token"]
        )
        filenames.pop(filenames.index(dataset_filename))
        (body,) = pull_request.created
        assert body.startswith(process_dataset._CHANGE_SUMMARY_MARKER)
        output = pathlib.Path(filenames[0]).relative_to(test_subdirectory).as_posix()
        assert f"| {output} | 2 | 0 | 0 |" in body
        assert "test.pbtxt" not in body

    def test_change_summary_edits_its_earlier_comment(self, setup, pull_request):
        test_subdirectory, _ = setup
        marker = process_dataset._CHANGE_SUMMARY_MARKER
        older = _FakeComment(f"{marker}\nChange summary: older")
        earlier = _FakeComment(f"{marker}\nChange summary: stale")
        # Each of these comes after the comment to edit, so it would be picked if
        # its author or its missing marker were not checked.
        quoted = _FakeComment(f"{marker}\nA person's comment", user_type="User")
        unmarked = _FakeComment("Change summary: from before the marker")
        pull_request.comments = [older, earlier, quoted, unmarked]
        _submit_without_reaction_ids(test_subdirectory)
        self._run(test_subdirectory, ["--issue", "1", "--token", "token"])
        assert not pull_request.created
        assert earlier.edited
        assert "| 2 | 0 | 0 |" in earlier.body
        assert not older.edited
        assert not quoted.edited
        assert not unmarked.edited

    def test_modify_dataset(self, setup):
        test_subdirectory, dataset_filename = setup
        dataset = message_helpers.load_message(dataset_filename, dataset_pb2.Dataset)
        # Modify the existing reaction...
        reaction1 = dataset.reactions[0]
        reaction1.inputs["methylamine"].components[0].amount.moles.value = 2
        # ...and add a new reaction.
        reaction = reaction_pb2.Reaction()
        ethylamine = reaction.inputs["ethylamine"]
        component = ethylamine.components.add()
        component.identifiers.add(type="SMILES", value="CCN")
        component.is_limiting = True
        component.amount.moles.value = 2
        component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
        reaction.outcomes.add().conversion.value = 25
        reaction.provenance.record_created.time.value = "2020-01-01"
        reaction.provenance.record_created.person.username = "test"
        reaction.provenance.record_created.person.email = "test@example.com"
        reaction.reaction_id = "test"
        dataset.reactions.add().CopyFrom(reaction)
        message_helpers.save_message(dataset, dataset_filename)
        added, removed, changed, filenames = self._run(test_subdirectory)
        assert not removed
        assert changed == {"ord-10aed8b5dffe41fab09f5b2cc9c58ad9"}
        # Editing a dataset already in the repository leaves it in the format it
        # has: rewriting it as Parquet would rename a published path and delete
        # the .pb.gz, which is a corpus-wide decision rather than a side effect
        # of correcting one dataset. New submissions get the standard format.
        assert filenames == [dataset_filename]
        assert dataset_filename.endswith(".pb.gz")
        # Check for preservation of dataset and record IDs.
        updated_dataset = message_helpers.load_message(
            dataset_filename, dataset_pb2.Dataset
        )
        assert len(updated_dataset.reactions) == 2
        assert dataset.dataset_id == updated_dataset.dataset_id
        assert (
            dataset.reactions[0].reaction_id == updated_dataset.reactions[0].reaction_id
        )
        assert updated_dataset.reactions[1].reaction_id.startswith("ord-")
        assert added == {updated_dataset.reactions[1].reaction_id}

    def test_modify_dataset_with_explicit_output_format(self, setup):
        # --output_format is how a deliberate one-off conversion is requested,
        # so it has to beat the preservation rule above rather than lose to it.
        test_subdirectory, dataset_filename = setup
        dataset = message_helpers.load_message(dataset_filename, dataset_pb2.Dataset)
        dataset.reactions[0].inputs["methylamine"].components[0].amount.moles.value = 2
        message_helpers.save_message(dataset, dataset_filename)
        _, _, _, filenames = self._run(
            test_subdirectory, ["--output_format", ".parquet"]
        )
        assert not pathlib.Path(dataset_filename).exists()
        assert filenames == [dataset_filename.replace(".pb.gz", ".parquet")]
        assert len(parquet.load_dataset(filenames[0]).reactions) == 1

    def test_modify_reaction_id(self, setup):
        test_subdirectory, dataset_filename = setup
        dataset = message_helpers.load_message(dataset_filename, dataset_pb2.Dataset)
        dataset.reactions[0].reaction_id = "test_rename"
        message_helpers.save_message(dataset, dataset_filename)
        added, removed, changed, filenames = self._run(test_subdirectory)
        assert removed == {"ord-10aed8b5dffe41fab09f5b2cc9c58ad9"}
        assert not changed
        assert filenames == [dataset_filename]
        # "test_rename" is not a canonical ID, so the update replaces it.
        updated_dataset = message_helpers.load_message(
            dataset_filename, dataset_pb2.Dataset
        )
        (reaction,) = updated_dataset.reactions
        assert reaction.reaction_id.startswith("ord-")
        assert added == {reaction.reaction_id}

    def test_add_dataset_with_validation_errors(self, setup):
        test_subdirectory, _ = setup
        reaction = reaction_pb2.Reaction()
        ethylamine = reaction.inputs["ethylamine"]
        component = ethylamine.components.add()
        component.identifiers.add(type="SMILES", value="#")
        component.is_limiting = True
        component.amount.moles.value = 2
        component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
        reaction.outcomes.add().conversion.value = 25
        dataset = dataset_pb2.Dataset(
            name="test", description="test", reactions=[reaction]
        )
        dataset_filename = pathlib.Path(test_subdirectory) / "test.pbtxt"
        message_helpers.save_message(dataset, dataset_filename)
        with pytest.raises(
            validations.ValidationError, match="could not validate SMILES"
        ):
            self._run(test_subdirectory)

    def test_add_sharded_dataset_with_validation_errors(self, setup):
        test_subdirectory, _ = setup
        reaction = reaction_pb2.Reaction()
        ethylamine = reaction.inputs["ethylamine"]
        component = ethylamine.components.add()
        component.identifiers.add(type="SMILES", value="CCN")
        component.is_limiting = True
        component.amount.moles.value = 2
        component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
        reaction.outcomes.add().conversion.value = 25
        reaction.provenance.record_created.time.value = "2021-02-09"
        reaction.provenance.record_created.person.username = "bob"
        reaction.provenance.record_created.person.email = "bob@bob.com"
        dataset1 = dataset_pb2.Dataset(
            name="test1", description="test2", reactions=[reaction]
        )
        dataset1_filename = pathlib.Path(test_subdirectory) / "test1.pbtxt"
        message_helpers.save_message(dataset1, dataset1_filename)
        reaction.inputs["ethylamine"].components[0].identifiers[0].value = "#"
        dataset2 = dataset_pb2.Dataset(
            name="test2", description="test2", reactions=[reaction]
        )
        dataset2_filename = pathlib.Path(test_subdirectory) / "test2.pbtxt"
        message_helpers.save_message(dataset2, dataset2_filename)
        with pytest.raises(
            validations.ValidationError, match="could not validate SMILES"
        ):
            self._run(test_subdirectory)

    def test_modify_dataset_with_validation_errors(self, setup):
        test_subdirectory, dataset_filename = setup
        dataset = message_helpers.load_message(dataset_filename, dataset_pb2.Dataset)
        reaction = dataset.reactions[0]
        reaction.inputs["methylamine"].components[0].amount.moles.value = -2
        message_helpers.save_message(dataset, dataset_filename)
        with pytest.raises(validations.ValidationError, match="must be non-negative"):
            self._run(test_subdirectory)

    def test_add_dataset_with_too_large_reaction(self, setup):
        test_subdirectory, _ = setup
        reaction = reaction_pb2.Reaction()
        ethylamine = reaction.inputs["ethylamine"]
        component = ethylamine.components.add()
        component.identifiers.add(type="SMILES", value="CCN")
        component.is_limiting = True
        component.amount.moles.value = 2
        component.amount.moles.units = reaction_pb2.Moles.MILLIMOLE
        reaction.outcomes.add().conversion.value = 25
        image = reaction.observations.add().image
        image.bytes_value = b"test data value"
        image.format = "png"
        reaction.provenance.record_created.time.value = "2023-07-01"
        reaction.provenance.record_created.person.name = "test"
        reaction.provenance.record_created.person.email = "test@example.com"
        dataset = dataset_pb2.Dataset(
            name="test", description="test", reactions=[reaction]
        )
        dataset_filename = pathlib.Path(test_subdirectory) / "test.pbtxt"
        message_helpers.save_message(dataset, dataset_filename)
        with pytest.raises(ValueError, match="larger than --max_size"):
            self._run(test_subdirectory, ["--max_size", "0.0"])

    def test_delete_dataset(self, setup):
        test_subdirectory, dataset_filename = setup
        subprocess.run(["git", "rm", dataset_filename], check=True)
        added, removed, changed, filenames = self._run(test_subdirectory)
        assert not added
        assert len(removed) == 1
        assert not changed
        assert not filenames

    def test_replace_dataset(self, setup):
        test_subdirectory, dataset_filename = setup
        dataset = message_helpers.load_message(dataset_filename, dataset_pb2.Dataset)
        this_dataset_filename = pathlib.Path(test_subdirectory) / "test.pbtxt"
        message_helpers.save_message(dataset, this_dataset_filename)
        subprocess.run(["git", "rm", dataset_filename], check=True)
        added, removed, changed, filenames = self._run(test_subdirectory)
        assert len(added) == 1
        assert len(removed) == 1
        assert not changed
        assert len(filenames) == 1

    def test_replace_dataset_at_its_own_path(self, setup, pull_request):
        # A replacement keeps the dataset ID of the dataset it deletes, so in the
        # same format it is written to the deleted path, and both inputs report
        # under that one row of the change summary.
        test_subdirectory, dataset_filename = setup
        dataset = message_helpers.load_message(dataset_filename, dataset_pb2.Dataset)
        dataset.reactions[0].ClearField("reaction_id")
        message_helpers.save_message(
            dataset, pathlib.Path(test_subdirectory) / "test.pbtxt"
        )
        subprocess.run(["git", "rm", dataset_filename], check=True)
        added, removed, changed, filenames = self._run(
            test_subdirectory,
            ["--output_format", ".pb.gz", "--issue", "1", "--token", "token"],
        )
        assert filenames == [dataset_filename]
        (reaction,) = message_helpers.load_message(
            dataset_filename, dataset_pb2.Dataset
        ).reactions
        assert added == {reaction.reaction_id}
        assert removed == {"ord-10aed8b5dffe41fab09f5b2cc9c58ad9"}
        assert not changed
        (body,) = pull_request.created
        output = pathlib.Path(dataset_filename).relative_to(test_subdirectory)
        assert body.count(output.as_posix()) == 1
        assert f"| {output.as_posix()} | 1 | 1 | 0 |" in body


class TestDatasetSuffix:
    @pytest.mark.parametrize(
        ("filename", "expected"),
        [
            ("dataset.pb", ".pb"),
            ("dataset.binpb", ".binpb"),
            ("dataset.pbtxt", ".pbtxt"),
            ("dataset.txtpb", ".txtpb"),
            ("dataset.parquet", ".parquet"),
            ("data/4d/ord_dataset-abc.pb.gz", ".pb.gz"),
            ("dataset.binpb.gz", ".binpb.gz"),
            ("dataset.txtpb.gz", ".txtpb.gz"),
            # Dots earlier in the basename are not part of the format suffix.
            ("Dreher_exp1.revised.binpb", ".binpb"),
            ("dataset", ""),
        ],
    )
    def test_dataset_suffix(self, filename, expected):
        assert process_dataset._dataset_suffix(filename) == expected


class TestLoadBaseDataset:
    """Covers the format dispatch used to read a file's base revision out of git.

    Text formats are the reason this matters: parsing a .pbtxt/.txtpb base revision
    as binary silently fails, so every accepted suffix is round-tripped here.
    """

    @pytest.mark.parametrize(
        "suffix",
        [".pb", ".binpb", ".pbtxt", ".txtpb", ".pb.gz", ".binpb.gz", ".txtpb.gz"],
    )
    def test_reads_base_revision(self, tmp_path, monkeypatch, suffix):
        monkeypatch.chdir(tmp_path)
        subprocess.run(["git", "init", "-b", "main"], check=True)
        subprocess.run(
            ["git", "config", "--local", "user.email", "test@ord-schema"], check=True
        )
        subprocess.run(
            ["git", "config", "--local", "user.name", "Test Runner"], check=True
        )
        base = dataset_pb2.Dataset(
            name="base",
            description="base",
            dataset_id="ord_dataset-64b14868c5cd46dd8e75560fd3589a6b",
        )
        filename = f"dataset{suffix}"
        message_helpers.save_message(base, filename)
        subprocess.run(["git", "add", filename], check=True)
        subprocess.run(["git", "commit", "-m", "Initial commit"], check=True)
        # Overwrite the working copy: the committed revision is now the only
        # place the original name survives, so a wrong parse cannot pass.
        message_helpers.save_message(dataset_pb2.Dataset(name="modified"), filename)
        loaded = process_dataset._load_base_dataset(
            process_dataset.FileStatus(filename, "M", ""), "main"
        )
        assert loaded is not None  # Only added ("A") files have no base revision.
        assert loaded.name == "base"
        assert loaded.description == "base"
        assert loaded.dataset_id == base.dataset_id

    def test_added_file_has_no_base_revision(self):
        assert (
            process_dataset._load_base_dataset(
                process_dataset.FileStatus("dataset.binpb", "A", ""), "main"
            )
            is None
        )


def _load_modified_dataset():
    return process_dataset._load_base_dataset(
        process_dataset.FileStatus("dataset.pb", "M", ""), "main"
    )


@pytest.mark.skipif(shutil.which("git-lfs") is None, reason="needs git-lfs")
class TestLoadLfsBaseDataset:
    """Covers where an LFS-tracked base revision is read from.

    Two local file:// stores stand in for the Hugging Face mirror, which the
    committed .lfsconfig names, and GitHub, which CI configures as lfs.url.
    """

    @pytest.fixture
    def store_in(self, tmp_path, monkeypatch):
        """Commits an LFS-tracked base dataset; the returned callable stores it."""
        stores = {name: tmp_path / f"{name}.git" for name in ("mirror", "github")}
        for store in stores.values():
            subprocess.run(["git", "init", "--quiet", "--bare", store], check=True)
        work = tmp_path / "work"
        work.mkdir()
        monkeypatch.chdir(work)

        def git(*args):
            subprocess.run(["git", *args], check=True, capture_output=True)

        git("init", "--quiet", "-b", "main")
        git("config", "--local", "user.email", "test@ord-schema")
        git("config", "--local", "user.name", "Test Runner")
        git("config", "--local", "commit.gpgsign", "false")
        # The LFS filter without `git lfs install`, which would also write hooks.
        git("config", "--local", "filter.lfs.clean", "git-lfs clean -- %f")
        git("config", "--local", "filter.lfs.smudge", "git-lfs smudge -- %f")
        git("config", "--local", "filter.lfs.process", "git-lfs filter-process")
        git("config", "--local", "filter.lfs.required", "true")
        # git lfs's file:// transfer adapter needs a file:// remote to start,
        # whatever lfs.url names.
        git("remote", "add", "origin", stores["github"].as_uri())
        git("config", "--local", "lfs.url", stores["github"].as_uri())
        pathlib.Path(".gitattributes").write_text(
            "*.pb filter=lfs diff=lfs merge=lfs -text\n"
        )
        pathlib.Path(".lfsconfig").write_text(
            f"[lfs]\n\turl = {stores['mirror'].as_uri()}\n"
        )
        message_helpers.save_message(dataset_pb2.Dataset(name="base"), "dataset.pb")
        git("add", ".gitattributes", ".lfsconfig", "dataset.pb")
        git("commit", "--quiet", "-m", "base")
        message_helpers.save_message(dataset_pb2.Dataset(name="modified"), "dataset.pb")
        objects = pathlib.Path(".git/lfs/objects")
        (local,) = [path for path in objects.rglob("*") if path.is_file()]

        def store_in(*names):
            for name in names:
                target = stores[name] / "lfs" / "objects" / local.relative_to(objects)
                target.parent.mkdir(parents=True)
                shutil.copy(local, target)
            # From here on only the stores hold the object.
            shutil.rmtree(objects)

        return store_in

    def test_reads_the_mirror(self, store_in):
        store_in("mirror")  # The configured endpoint lacks it.
        assert _load_modified_dataset().name == "base"

    def test_tries_the_mirror_first_and_stops_there(self, store_in, monkeypatch):
        store_in("mirror", "github")
        configs = []
        run_smudge = process_dataset._run_smudge

        def spy(pointer, config=(), **kwargs):
            configs.append(list(config))
            return run_smudge(pointer, config, **kwargs)

        monkeypatch.setattr(process_dataset, "_run_smudge", spy)
        assert _load_modified_dataset().name == "base"
        assert len(configs) == 1
        option, value = configs[0]
        assert option == "-c"
        assert value.startswith("lfs.url=")
        assert value.endswith("/mirror.git")

    def test_falls_back_to_the_configured_endpoint(self, store_in, caplog):
        store_in("github")
        with caplog.at_level(logging.WARNING):
            assert _load_modified_dataset().name == "base"
        assert "cannot serve main:dataset.pb" in caplog.text

    def test_raises_when_neither_store_has_it(self, store_in):
        store_in()
        with pytest.raises(subprocess.CalledProcessError, match="non-zero exit"):
            _load_modified_dataset()

    def test_a_pointer_passed_through_is_not_content(self, store_in, monkeypatch):
        store_in("mirror", "github")
        # git lfs then exits 0 with the pointer itself as its output.
        monkeypatch.setenv("GIT_LFS_SKIP_SMUDGE", "1")
        with pytest.raises(ValueError, match="returned the pointer instead"):
            _load_modified_dataset()

    def test_mirror_comes_from_the_base_revision(self, store_in, tmp_path):
        store_in("mirror")
        # A submission cannot redirect the read by editing its own .lfsconfig.
        pathlib.Path(".lfsconfig").write_text(
            f"[lfs]\n\turl = {(tmp_path / 'elsewhere.git').as_uri()}\n"
        )
        assert _load_modified_dataset().name == "base"

    def test_no_mirror_without_an_lfsconfig(self, store_in):
        store_in("github")
        subprocess.run(["git", "rm", "--quiet", ".lfsconfig"], check=True)
        subprocess.run(["git", "commit", "--quiet", "-m", "no mirror"], check=True)
        assert process_dataset._mirror_lfs_url("main") is None
        assert _load_modified_dataset().name == "base"
