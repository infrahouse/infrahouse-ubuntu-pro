"""Tests for the Packer command line that packer-build.py's ``build()`` runs.

``build()`` turns the arguments parameter, ``/infrahouse/ubuntu-pro/args``, into
``packer build -var ...``. A variable it leaves out is one packer.pkr.hcl may
require, and the build stops before launching anything; one it passes wrong
launches the build instance wrong. These tests read the command ``build()``
hands to subprocess, with boto3 and subprocess replaced: nothing reaches AWS
and Packer never runs.
"""

import importlib.util
import json
import re
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKER_BUILD_PATH = REPO_ROOT / "packer-build.py"
PACKER_TEMPLATE_PATH = REPO_ROOT / "packer.pkr.hcl"

ARGS_PARAMETER = "/infrahouse/ubuntu-pro/args"

# What /infrahouse/ubuntu-pro/args holds, with made-up values.
ARGS = {
    "region": "us-west-1",
    "ssh_keypair_name": "infrahouse-ubuntu-pro",
    "ssh_private_key": "made-up key, never used to connect\n",
    "subnet_id": "subnet-0123456789abcdef0",
    "security_group_id": "sg-0123456789abcdef0",
    "iam_instance_profile": "infrahouse-ubuntu-pro-build",
    "ami_regions": ["us-east-1", "us-east-2"],
}


class PackerTemplate:  # pylint: disable=too-few-public-methods
    """packer.pkr.hcl, read for the variables it declares."""

    def __init__(self, path: Path = PACKER_TEMPLATE_PATH) -> None:
        """Read the template.

        :param path: The template's path.
        """
        self._text = path.read_text(encoding="utf-8")

    @property
    def required_variables(self) -> List[str]:
        """Names of the variables the template declares without a default.

        Packer refuses to build until each of these has a value.

        :return: The variables' names, in file order.
        """
        blocks = re.findall(r'^variable "(\w+)" \{\n(.*?)^\}', self._text, re.M | re.S)
        return [
            name
            for name, body in blocks
            if not re.search(r"^\s*default\s*=", body, re.M)
        ]


class FakeSSM:
    """SSM client holding the arguments parameter; records parameters written."""

    def __init__(self) -> None:
        """Start with no arguments parameter and nothing written."""
        self.args: Optional[Dict] = None
        self.written: List[Dict] = []

    def get_parameter(self, **kwargs: Any) -> Dict:
        """Return the arguments parameter, as the real client would.

        :param kwargs: The call's arguments: the arguments parameter, decrypted.
        :return: A GetParameter response.
        """
        assert kwargs == {"Name": ARGS_PARAMETER, "WithDecryption": True}
        return {"Parameter": {"Value": json.dumps(self.args)}}

    def put_parameter(self, **kwargs: Any) -> None:
        """Record a parameter written.

        :param kwargs: The call's arguments.
        """
        self.written.append(kwargs)


class BuildHarness:
    """Runs ``build()`` of a freshly loaded packer-build.py, with boto3 and subprocess replaced.

    Records each command ``build()`` runs, and what the SSH key file it names
    held at that moment.
    """

    def __init__(self, key_dir: Path) -> None:
        """Load packer-build.py and replace its boto3 and subprocess with fakes.

        A fresh module per harness means one test's fakes never reach another.

        :param key_dir: The directory ``build()`` writes the SSH key file to,
            where the caller has pointed ``tempfile``.
        """
        self.key_dir = key_dir
        self.packer_runs: List[List[str]] = []
        self.keys_read: List[str] = []
        self._ssm = FakeSSM()
        self._module = self._load_packer_build()
        self._module.boto3 = SimpleNamespace(client=self._client)
        self._module.subprocess = SimpleNamespace(run=self._run)

    def build(self, args: Dict, codename: str = "noble") -> None:
        """Run ``build()`` with *args* as the arguments parameter.

        :param args: The arguments parameter's value.
        :param codename: The Ubuntu release to build.
        """
        self._ssm.args = args
        self._module.build(codename)

    def only_packer_run(self) -> List[str]:
        """The one Packer command ``build()`` ran.

        :return: The command line.
        """
        assert len(self.packer_runs) == 1, self.packer_runs
        return self.packer_runs[0]

    def only_packer_vars(self) -> Dict[str, str]:
        """The variables of the one Packer command ``build()`` ran.

        :return: The variables' values by name.
        """
        return self.packer_vars(self.only_packer_run())

    @staticmethod
    def packer_vars(cmd: List[str]) -> Dict[str, str]:
        """Map each ``-var name=value`` on a Packer command line to its value.

        :param cmd: A ``packer build`` command line.
        :return: The variables' values by name.
        """
        pairs = [cmd[i + 1].split("=", 1) for i, arg in enumerate(cmd) if arg == "-var"]
        values = dict(pairs)
        assert len(values) == len(pairs), f"a variable is passed twice: {cmd}"
        return values

    def _client(self, service: str, region_name: Optional[str] = None) -> FakeSSM:
        """Stand in for ``boto3.client``: every client is the fake SSM.

        :param service: The AWS service asked for.
        :param region_name: The region asked for, if any.
        :return: The fake SSM client.
        """
        assert service == "ssm", service
        del region_name
        return self._ssm

    @staticmethod
    def _load_packer_build() -> ModuleType:
        """Load packer-build.py as a module, afresh.

        Its name has a hyphen, which an import statement can't spell, so
        importlib loads it from its path.

        :return: The loaded module.
        """
        spec = importlib.util.spec_from_file_location("packer_build", PACKER_BUILD_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _run(self, cmd: List[str], check: bool) -> None:
        """Stand in for ``subprocess.run``: record the command and the key it names.

        :param cmd: The command line.
        :param check: Whether a non-zero exit would raise.
        """
        assert check, "build() must fail when Packer does"
        self.packer_runs.append(cmd)
        key_file = Path(self.packer_vars(cmd)["ssh_private_key_file"])
        self.keys_read.append(key_file.read_text(encoding="utf-8"))


@pytest.fixture(name="harness")
def harness_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> BuildHarness:
    """A harness around a freshly loaded packer-build.py.

    Runs in an empty directory, so no ``manifest.json`` from an earlier build is
    read, and writes the SSH key file to a directory of its own, so a test can
    see that the file is gone afterwards.

    :param monkeypatch: pytest's monkeypatch, to point ``tempfile`` at the key
        directory and change the working directory, both undone after the test.
    :param tmp_path: pytest's per-test directory, holding both directories.
    :return: The harness.
    """
    key_dir = tmp_path / "keys"
    key_dir.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(key_dir))
    monkeypatch.chdir(work_dir)
    return BuildHarness(key_dir)


def test_build_passes_the_instance_profile(harness: BuildHarness) -> None:
    """Packer launches the build instance with the arguments' instance profile.

    Session Manager reaches the instance through its SSM agent, which needs the
    profile's role to register.
    """
    harness.build(ARGS)

    assert harness.only_packer_vars()["iam_instance_profile"] == (
        "infrahouse-ubuntu-pro-build"
    )


def test_build_command_line(harness: BuildHarness) -> None:
    """The whole command line: every variable, from the arguments parameter."""
    harness.build(ARGS)

    cmd = harness.only_packer_run()
    assert cmd[:2] == ["packer", "build"]
    assert cmd[-1] == "."
    variables = harness.packer_vars(cmd)
    key_file = Path(variables.pop("ssh_private_key_file"))
    assert variables == {
        "region": "us-west-1",
        "ssh_keypair_name": "infrahouse-ubuntu-pro",
        "security_group_id": "sg-0123456789abcdef0",
        "subnet_id": "subnet-0123456789abcdef0",
        "iam_instance_profile": "infrahouse-ubuntu-pro-build",
        "ubuntu_codename": "noble",
        "ami_groups": '["all"]',
        "ami_regions": '["us-east-1", "us-east-2"]',
    }
    assert key_file.parent == harness.key_dir
    assert harness.keys_read == [ARGS["ssh_private_key"]]
    assert not key_file.exists(), "the SSH key file outlived the build"


def test_build_passes_every_variable_packer_requires(harness: BuildHarness) -> None:
    """Each variable packer.pkr.hcl declares without a default is on the command line.

    A required variable added to the template and not to ``build()`` stops every
    build before it launches anything.
    """
    required = PackerTemplate().required_variables
    assert "region" in required, f"the template wasn't read: {required}"

    harness.build(ARGS)

    missing = set(required) - set(harness.only_packer_vars())
    assert not missing, f"packer.pkr.hcl requires {sorted(missing)}"


def test_build_without_ami_regions_copies_nowhere(harness: BuildHarness) -> None:
    """With no ``ami_regions`` in the arguments, Packer is given none."""
    args = {key: value for key, value in ARGS.items() if key != "ami_regions"}

    harness.build(args)

    assert "ami_regions" not in harness.only_packer_vars()


def test_build_without_instance_profile_never_runs_packer(
    harness: BuildHarness,
) -> None:
    """An arguments parameter without the profile stops the build before Packer.

    That is an arguments parameter from before the profile existed. Without a
    profile the instance's SSM agent can't register and Session Manager can't
    reach it, so the build fails here, by name, and removes the SSH key file.
    """
    args = {key: value for key, value in ARGS.items() if key != "iam_instance_profile"}

    with pytest.raises(KeyError, match="iam_instance_profile"):
        harness.build(args)

    assert not harness.packer_runs
    assert not list(harness.key_dir.iterdir()), "the SSH key file was left behind"
