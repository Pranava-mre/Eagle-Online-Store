import hashlib
import random
import time

from backend.blob_storage import CARTS_BLOB_FOLDER, BlobConflictError, BlobNotFoundError

MAX_ATTEMPTS = 20


class CartStore:
    """Stores one JSON cart per user in blob storage.

    Updates are optimistic: a change is retried if another request modified the same cart in the meantime.
    """

    def __init__(self, storage, folder=CARTS_BLOB_FOLDER):
        self.storage = storage
        self.folder = folder

    def _name(self, user_id):
        return f'{self.folder}/{hashlib.sha256(user_id.encode("utf-8")).hexdigest()}.json'

    @staticmethod
    def _validate(cart):
        if not isinstance(cart, dict) or any(not isinstance(key, str) or type(value) is not int or not 1 <= value <= 999 for key, value in cart.items()):
            raise ValueError('Invalid stored cart')
        return cart

    def _read(self, user_id):
        cart, etag = self.storage.read_json(self._name(user_id))
        return ({}, None) if cart is None else (self._validate(cart), etag)

    def read(self, user_id):
        return self._read(user_id)[0]

    def clear(self, user_id):
        try:
            self.storage.delete(self._name(user_id))
        except BlobNotFoundError:
            pass

    def change(self, user_id, product_id, delta):
        name = self._name(user_id)
        for _attempt in range(MAX_ATTEMPTS):
            cart, etag = self._read(user_id)
            quantity = max(0, min(999, cart.get(product_id, 0) + delta))
            if quantity:
                cart[product_id] = quantity
            else:
                cart.pop(product_id, None)
            try:
                if etag:
                    self.storage.write_json(name, cart, etag=etag)
                else:
                    self.storage.write_json(name, cart, overwrite=False)
                return cart
            except BlobConflictError:
                time.sleep(random.uniform(0, 0.05))
        raise BlobConflictError('The cart is being updated too frequently. Please try again.')
