import unittest

from backend.blob_storage import BlobConflictError, BlobNotFoundError, BlobStorage, BlobStorageError, LockTimeoutError
from backend.blob_test_support import make_storage


class BlobStorageTest(unittest.TestCase):
    def setUp(self):
        self.storage, self.container = make_storage('/team/store/')

    def test_blobs_are_organized_under_the_prefix(self):
        self.storage.write_text('catalog.csv', 'a,b\n')
        self.storage.write_bytes('images/one.jpeg', b'1')
        self.assertEqual(sorted(self.container.blobs), ['team/store/catalog.csv', 'team/store/images/one.jpeg'])
        self.assertEqual(self.storage.read_text('catalog.csv'), 'a,b\n')
        self.assertTrue(self.storage.exists('catalog.csv'))
        self.assertEqual(self.storage.list_files('images'), ['one.jpeg'])

    def test_text_stream_strips_bom_and_preserves_embedded_newlines(self):
        self.storage.write_bytes('catalog.csv', b'\xef\xbb\xbfa,b\r\n"x\r\ny",z\r\n')
        with self.storage.open_text('catalog.csv') as stream:
            self.assertEqual(stream.read(), 'a,b\r\n"x\r\ny",z\r\n')

    def test_missing_blob_and_azure_errors_are_translated(self):
        with self.assertLogs('backend.blob_storage', level='WARNING'):
            with self.assertRaises(BlobNotFoundError):
                self.storage.read_bytes('missing.csv')
        self.container.unavailable = True
        with self.assertLogs('backend.blob_storage', level='ERROR'):
            with self.assertRaises(BlobStorageError) as raised:
                self.storage.write_bytes('catalog.csv', b'x')
        self.assertNotIsInstance(raised.exception, BlobNotFoundError)

    def test_overwrite_and_delete(self):
        self.storage.write_bytes('a.csv', b'1')
        self.storage.write_bytes('a.csv', b'2')
        self.assertEqual(self.storage.read_bytes('a.csv'), b'2')
        self.storage.delete('a.csv')
        self.assertFalse(self.storage.exists('a.csv'))

    def test_conditional_writes_detect_concurrent_changes(self):
        first_etag = self.storage.write_bytes('a.json', b'1')
        with self.assertRaises(BlobConflictError):
            self.storage.write_bytes('a.json', b'x', overwrite=False)
        second_etag = self.storage.write_bytes('a.json', b'2', etag=first_etag)
        with self.assertRaises(BlobConflictError):
            self.storage.write_bytes('a.json', b'3', etag=first_etag)
        with self.assertRaises(BlobConflictError):
            self.storage.delete('a.json', etag=first_etag)
        self.storage.delete('a.json', etag=second_etag)
        with self.assertRaises(BlobConflictError):
            self.storage.write_bytes('a.json', b'4', etag=second_etag)

    def test_lock_is_exclusive_released_and_expires(self):
        with self.storage.lock('orders/a.lock'):
            with self.assertRaises(LockTimeoutError):
                with self.storage.lock('orders/a.lock', timeout=0.2, poll_interval=0.05):
                    pass
        with self.storage.lock('orders/a.lock', timeout=0.2):
            pass
        self.assertFalse(self.storage.exists('orders/a.lock'))
        self.storage.write_json('orders/stale.lock', {'expires': 1})
        with self.storage.lock('orders/stale.lock', timeout=0.2):
            pass
        self.storage.write_bytes('orders/corrupt.lock', b'not json')
        with self.storage.lock('orders/corrupt.lock', timeout=0.2):
            pass

    def test_invalid_names_and_configuration_are_rejected(self):
        for name in ('../secret.csv', '/abs.csv', 'a//b.csv', 'a\\b.csv', ''):
            with self.assertRaises(ValueError):
                self.storage.blob_name(name)
        with self.assertRaises(BlobStorageError):
            BlobStorage('', 'container')
        with self.assertLogs('backend.blob_storage', level='ERROR'):
            with self.assertRaises(BlobStorageError):
                BlobStorage('not a connection string', 'container')


if __name__ == '__main__':
    unittest.main()
