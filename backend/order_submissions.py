import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock


class OrderSubmissionStore:
    def __init__(self, directory):
        self.directory = Path(directory)

    def _paths(self, submission_id):
        self.directory.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(submission_id.encode('utf-8')).hexdigest()
        return self.directory / f'{key}.json', self.directory / f'{key}.lock'

    @contextmanager
    def lock(self, submission_id, timeout=10):
        _, lock_path = self._paths(submission_id)
        with FileLock(lock_path, timeout=timeout):
            yield

    def read(self, submission_id):
        path, _ = self._paths(submission_id)
        if not path.exists():
            return None
        with path.open(encoding='utf-8') as source:
            value = json.load(source)
        if not isinstance(value, dict):
            raise ValueError('Invalid order submission record.')
        return value

    def write(self, submission_id, record):
        path, _ = self._paths(submission_id)
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.directory, delete=False) as target:
                temporary_path = Path(target.name)
                json.dump(record, target, separators=(',', ':'))
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary_path, path)
        finally:
            if temporary_path and temporary_path.exists():
                temporary_path.unlink()