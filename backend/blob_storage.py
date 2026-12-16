"""Azure Blob Storage access shared by the catalog, mapping, attachment, account, cart and order-state features."""
import io
import json
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ResourceExistsError, ResourceModifiedError, ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, ContentSettings

logger = logging.getLogger(__name__)

# Blob names (relative to AZURE_BLOB_PREFIX) of the resources previously read from local paths.
CATALOG_BLOB_NAME = 'smartsheet_catalog_modified.csv'
MATERIAL_MAPPING_BLOB_NAME = 'permanent_material_mapping.csv'
ATTACHMENTS_BLOB_FOLDER = 'Catalog_Images'
CARTS_BLOB_FOLDER = 'carts'
ORDER_SUBMISSIONS_BLOB_FOLDER = 'order_submissions'


class BlobStorageError(OSError):
    """Azure Blob Storage could not be reached or an operation on it failed."""


class BlobNotFoundError(BlobStorageError):
    """The requested blob does not exist."""


class BlobConflictError(BlobStorageError):
    """A conditional write failed because the blob changed (or already exists)."""


class LockTimeoutError(Exception):
    """A blob lock could not be acquired in time."""


@dataclass(frozen=True)
class BlobData:
    data: bytes
    etag: Optional[str] = None
    last_modified: Optional[datetime] = None


class BlobStorage:
    """Reads and writes blobs under a fixed prefix of one container."""

    def __init__(self, connection_string=None, container=None, prefix='', container_client=None):
        self.prefix = (prefix or '').strip().strip('/')
        if container_client is None:
            if not connection_string or not container:
                raise BlobStorageError('Set AZURE_STORAGE_CONNECTION_STRING and AZURE_STORAGE_CONTAINER.')
            try:
                container_client = BlobServiceClient.from_connection_string(connection_string).get_container_client(container)
            except ValueError as error:
                # The message is not logged because it may echo parts of the connection string.
                logger.error('AZURE_STORAGE_CONNECTION_STRING is not a valid Azure Storage connection string.')
                raise BlobStorageError('AZURE_STORAGE_CONNECTION_STRING is not a valid Azure Storage connection string.') from error
        self._container = container_client

    def blob_name(self, name):
        """Return the full blob name for a name relative to the configured prefix."""
        parts = name.split('/') if isinstance(name, str) else []
        if not parts or any(part in ('', '.', '..') or '\\' in part for part in parts):
            raise ValueError(f'Invalid blob name: {name!r}')
        return '/'.join(([self.prefix] if self.prefix else []) + parts)

    @contextmanager
    def _translate_errors(self, action, full_name, conditional=False):
        try:
            yield
        except (ResourceNotFoundError, ResourceExistsError, ResourceModifiedError) as error:
            if conditional:
                logger.debug('Conditional %s of Azure blob %s was rejected: %s', action, full_name, error)
                raise BlobConflictError(f'Blob {full_name} changed during {action}.') from error
            if isinstance(error, ResourceNotFoundError):
                logger.warning('Azure blob %s not found while trying to %s.', full_name, action)
                raise BlobNotFoundError(f'Blob {full_name} was not found.') from error
            logger.error('Azure Blob Storage failed to %s %s: %s', action, full_name, error)
            raise BlobStorageError(f'Could not {action} blob {full_name}.') from error
        except AzureError as error:
            logger.error('Azure Blob Storage failed to %s %s: %s', action, full_name, error)
            raise BlobStorageError(f'Could not {action} blob {full_name}.') from error

    def download(self, name):
        full_name = self.blob_name(name)
        with self._translate_errors('read', full_name):
            downloader = self._container.get_blob_client(full_name).download_blob()
            data = downloader.readall()
            properties = downloader.properties
        return BlobData(data, getattr(properties, 'etag', None), getattr(properties, 'last_modified', None))

    def read_bytes(self, name):
        return self.download(name).data

    def read_text(self, name, encoding='utf-8-sig'):
        return self.read_bytes(name).decode(encoding)

    def open_text(self, name, encoding='utf-8-sig'):
        """Return an in-memory text stream suitable for the csv module."""
        return io.StringIO(self.read_text(name, encoding), newline='')

    def write_bytes(self, name, data, content_type=None, overwrite=True, etag=None, metadata=None):
        """Upload a blob and return its new ETag.

        With `etag` the write only succeeds if the blob is unchanged since it was read; with
        `overwrite=False` it only succeeds if the blob does not exist. A failed condition raises BlobConflictError.
        """
        full_name = self.blob_name(name)
        settings = ContentSettings(content_type=content_type) if content_type else None
        conditions = {'etag': etag, 'match_condition': MatchConditions.IfNotModified} if etag else {}
        with self._translate_errors('write', full_name, conditional=bool(etag) or not overwrite):
            result = self._container.get_blob_client(full_name).upload_blob(
                data, overwrite=overwrite or bool(etag), content_settings=settings, metadata=metadata, **conditions
            )
        return result.get('etag') if isinstance(result, dict) else None

    def get_metadata(self, name):
        """Return the blob's metadata dictionary."""
        full_name = self.blob_name(name)
        with self._translate_errors('read properties of', full_name):
            return dict(self._container.get_blob_client(full_name).get_blob_properties().metadata or {})

    def write_text(self, name, text, encoding='utf-8', content_type='text/csv; charset=utf-8', overwrite=True):
        return self.write_bytes(name, text.encode(encoding), content_type, overwrite)

    def read_json(self, name):
        """Return (parsed JSON, ETag), or (None, None) if the blob does not exist."""
        try:
            blob = self.download(name)
        except BlobNotFoundError:
            return None, None
        return json.loads(blob.data.decode('utf-8')), blob.etag

    def write_json(self, name, value, overwrite=True, etag=None):
        return self.write_bytes(name, json.dumps(value, separators=(',', ':')).encode('utf-8'), 'application/json', overwrite, etag)

    def exists(self, name):
        full_name = self.blob_name(name)
        with self._translate_errors('check', full_name):
            return self._container.get_blob_client(full_name).exists()

    def delete(self, name, etag=None):
        full_name = self.blob_name(name)
        conditions = {'etag': etag, 'match_condition': MatchConditions.IfNotModified} if etag else {}
        with self._translate_errors('delete', full_name, conditional=bool(etag)):
            self._container.get_blob_client(full_name).delete_blob(**conditions)

    @contextmanager
    def lock(self, name, ttl=600, timeout=10, poll_interval=0.25):
        """Hold an exclusive lock, stored as a blob, across all app instances.

        A lock older than `ttl` seconds is treated as abandoned by a crashed process and may be taken over.
        Raises LockTimeoutError if the lock is not acquired within `timeout` seconds.
        """
        deadline = time.monotonic() + timeout
        while True:
            payload = {'expires': time.time() + ttl}
            try:
                token = self.write_json(name, payload, overwrite=False)
                break
            except BlobConflictError:
                try:
                    current = self.download(name)
                except BlobNotFoundError:
                    continue
                try:
                    expires = float(json.loads(current.data.decode('utf-8'))['expires'])
                except (ValueError, TypeError, KeyError):
                    expires = 0
                if expires <= time.time():
                    try:
                        token = self.write_json(name, payload, etag=current.etag)
                        break
                    except BlobConflictError:
                        pass
            if time.monotonic() >= deadline:
                raise LockTimeoutError(f'Could not acquire lock {name}.')
            time.sleep(poll_interval)
        try:
            yield
        finally:
            try:
                self.delete(name, etag=token)
            except BlobConflictError:
                logger.warning('Lock %s was already released or taken over after it expired.', name)
            except BlobStorageError:
                logger.exception('Could not release lock %s; it will expire automatically.', name)

    def list_files(self, folder=''):
        """Return the names of blobs directly inside a folder, relative to that folder."""
        folder_name = self.blob_name(folder) if folder else self.prefix
        folder_prefix = f'{folder_name}/' if folder_name else ''
        with self._translate_errors('list', folder_prefix or '<container>'):
            names = [blob.name for blob in self._container.list_blobs(name_starts_with=folder_prefix or None)]
        relative_names = (name[len(folder_prefix):] for name in names)
        return [name for name in relative_names if name and '/' not in name]
