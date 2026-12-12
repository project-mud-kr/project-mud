from shutil import rmtree
from uuid import uuid4

import pytest

from mud.storage import DATA


@pytest.fixture
def workdir():
    root = (DATA / '.tmp').resolve()
    directory = root / f'mud-test-{uuid4().hex}'
    directory.mkdir(parents=True)
    try:
        yield directory
    finally:
        if directory.resolve().parent == root:
            rmtree(directory)
