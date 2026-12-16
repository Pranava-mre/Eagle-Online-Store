import hashlib

from backend.blob_storage import ORDER_SUBMISSIONS_BLOB_FOLDER


class OrderSubmissionStore:
    """Tracks order submissions in blob storage so failed submissions can be resumed without duplicating Smartsheet rows."""

    def __init__(self, storage, folder=ORDER_SUBMISSIONS_BLOB_FOLDER):
        self.storage = storage
        self.folder = folder

    def _name(self, submission_id, extension):
        return f'{self.folder}/{hashlib.sha256(submission_id.encode("utf-8")).hexdigest()}.{extension}'

    def lock(self, submission_id, timeout=10):
        """Context manager; raises LockTimeoutError if another request is processing the same submission."""
        return self.storage.lock(self._name(submission_id, 'lock'), timeout=timeout)

    def read(self, submission_id):
        value, _etag = self.storage.read_json(self._name(submission_id, 'json'))
        if value is not None and not isinstance(value, dict):
            raise ValueError('Invalid order submission record.')
        return value

    def write(self, submission_id, record):
        self.storage.write_json(self._name(submission_id, 'json'), record)
