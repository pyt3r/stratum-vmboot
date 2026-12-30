import pytest
from helpers import FakeVagrant, RecordingTailnet, copy_tree
from stratvm.host.ops import Lab


@pytest.fixture
def lab_root(tmp_path):
    """A lab checkout. It sits one level down so sibling checkouts stay inside tmp_path."""
    root = tmp_path / "lab"
    copy_tree(root)
    return root


@pytest.fixture
def make_lab(lab_root):
    """Build a Lab on `lab_root`.

    `states` maps VM names to Vagrant states and `default` covers the rest.
    The fake host is `lab.runner` and the recording tailnet is `lab.tailnet`.
    """

    def make(states=None, *, default="not_created", runner=None, **kwargs):
        options = {
            "runner": runner or FakeVagrant(states, default=default),
            "platform": "darwin",
            "tailnet": RecordingTailnet(),
            "http": lambda _url: 200,
        }
        return Lab(lab_root, **(options | kwargs))

    return make
