"""In-memory stand-in for an Azure container client, used by the unit tests."""
import itertools
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

from azure.core.exceptions import ResourceExistsError, ResourceModifiedError, ResourceNotFoundError, ServiceRequestError

from backend.blob_storage import BlobStorage


class FakeBlobClient:
    def __init__(self, container, name):
        self.container = container
        self.name = name

    def _check_available(self):
        if self.container.unavailable:
            raise ServiceRequestError('Simulated Azure outage.')

    def _check_etag(self, etag):
        if etag is None:
            return
        if self.name not in self.container.blobs:
            raise ResourceNotFoundError('The specified blob does not exist.')
        if self.container.etags[self.name] != etag:
            raise ResourceModifiedError('The condition specified using HTTP conditional header(s) is not met.')

    def download_blob(self):
        self._check_available()
        with self.container.mutex:
            if self.name not in self.container.blobs:
                raise ResourceNotFoundError('The specified blob does not exist.')
            data = self.container.blobs[self.name]
            etag = self.container.etags[self.name]
        properties = SimpleNamespace(etag=etag, last_modified=datetime(2026, 1, 1, tzinfo=timezone.utc))
        return SimpleNamespace(readall=lambda: data, properties=properties)

    def upload_blob(self, data, overwrite=False, content_settings=None, etag=None, match_condition=None, metadata=None):
        self._check_available()
        with self.container.mutex:
            self._check_etag(etag)
            if etag is None and not overwrite and self.name in self.container.blobs:
                raise ResourceExistsError('The specified blob already exists.')
            self.container.blobs[self.name] = bytes(data)
            self.container.metadata[self.name] = dict(metadata or {})
            new_etag = f'"0x{next(self.container.versions)}"'
            self.container.etags[self.name] = new_etag
        return {'etag': new_etag}

    def get_blob_properties(self):
        self._check_available()
        if self.name not in self.container.blobs:
            raise ResourceNotFoundError('The specified blob does not exist.')
        return SimpleNamespace(metadata=self.container.metadata.get(self.name, {}))

    def exists(self):
        self._check_available()
        return self.name in self.container.blobs

    def delete_blob(self, etag=None, match_condition=None):
        self._check_available()
        with self.container.mutex:
            self._check_etag(etag)
            if self.name not in self.container.blobs:
                raise ResourceNotFoundError('The specified blob does not exist.')
            del self.container.blobs[self.name]
            del self.container.etags[self.name]
            self.container.metadata.pop(self.name, None)


class FakeContainerClient:
    def __init__(self):
        self.blobs = {}
        self.etags = {}
        self.metadata = {}
        self.versions = itertools.count(1)
        self.mutex = threading.Lock()
        self.unavailable = False

    def get_blob_client(self, name):
        return FakeBlobClient(self, name)

    def list_blobs(self, name_starts_with=None):
        if self.unavailable:
            raise ServiceRequestError('Simulated Azure outage.')
        return [SimpleNamespace(name=name) for name in sorted(self.blobs) if name.startswith(name_starts_with or '')]


def make_storage(prefix='test-prefix'):
    container = FakeContainerClient()
    return BlobStorage(prefix=prefix, container_client=container), container
