import unittest
from concurrent.futures import ThreadPoolExecutor

from backend.blob_test_support import make_storage
from backend.cart_store import CartStore
from backend.order_submissions import OrderSubmissionStore


class CartStoreTest(unittest.TestCase):
    def test_isolation_and_concurrent_updates(self):
        storage, _container = make_storage()
        store = CartStore(storage)
        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(lambda _: store.change('user-1', 'item', 1), range(30)))
        self.assertEqual(store.read('user-1'), {'item': 30})
        self.assertEqual(store.read('user-2'), {})
        self.assertEqual(store.change('user-2', 'item', 1), {'item': 1})
        self.assertEqual(store.read('user-1'), {'item': 30})
        store.clear('user-1')
        store.clear('user-1')
        self.assertEqual(store.read('user-1'), {})

    def test_invalid_stored_cart_is_rejected(self):
        storage, _container = make_storage()
        store = CartStore(storage)
        storage.write_json(store._name('user-1'), {'item': 'many'})
        with self.assertRaises(ValueError):
            store.read('user-1')


class OrderSubmissionStoreTest(unittest.TestCase):
    def test_round_trip_and_lock(self):
        storage, container = make_storage()
        store = OrderSubmissionStore(storage)
        self.assertIsNone(store.read('submission-1'))
        store.write('submission-1', {'complete': False})
        self.assertEqual(store.read('submission-1'), {'complete': False})
        with store.lock('submission-1'):
            self.assertTrue(any(name.endswith('.lock') for name in container.blobs))
        self.assertFalse(any(name.endswith('.lock') for name in container.blobs))


if __name__ == '__main__':
    unittest.main()
