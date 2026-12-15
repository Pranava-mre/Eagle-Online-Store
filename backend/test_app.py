import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from werkzeug.security import generate_password_hash

from backend.app import create_app


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'catalog.csv'
        self.path.write_text('Item,Category,Unit,Price,Secondary Unit,Price\nGlasses,PPE,pair,1.30,box,15.60\nRespirator,PPE,ea,,,\n', encoding='utf-8')
        self.app = create_app({'TESTING': True, 'USERNAME': 'demo', 'PASSWORD': 'test-password', 'SECRET_KEY': 'test-secret', 'CATALOG_CSV_PATH': str(self.path), 'RATELIMIT_ENABLED': False})
        self.client = self.app.test_client()

    def login(self):
        return self.client.post('/api/login', json={'username': 'demo', 'password': 'test-password'})

    def test_authentication_and_csv_catalog(self):
        self.assertEqual(self.client.get('/api/catalog').status_code, 401)
        self.assertEqual(self.client.post('/api/login', json={'username': 'demo', 'password': 'wrong'}).status_code, 401)
        self.assertEqual(self.client.post('/api/login', json=['invalid']).status_code, 401)
        self.assertEqual(self.login().status_code, 200)
        response = self.client.get('/api/catalog')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json['products']), 3)
        self.assertEqual(sum(product['free'] for product in response.json['products']), 1)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.client.post('/api/logout').status_code, 200)
        self.assertEqual(self.client.get('/api/catalog').status_code, 401)

    def test_csv_changes_are_loaded_on_next_request(self):
        self.login()
        initial = self.client.get('/api/catalog').json['products']
        with self.path.open('a', encoding='utf-8') as output:
            output.write('Gloves,PPE,pair,4.00,,\n')
        updated = self.client.get('/api/catalog').json['products']
        self.assertEqual(len(updated), 4)
        self.assertEqual(initial[0]['id'], updated[0]['id'])

    def test_missing_csv_returns_safe_error(self):
        self.login()
        self.path.unlink()
        with self.assertLogs(self.app.logger, level='ERROR'):
            response = self.client.get('/api/catalog')
        self.assertEqual(response.status_code, 503)
        self.assertIn('CSV file', response.json['error'])

    def test_frontend_is_served(self):
        for path in ('/', '/app.js', '/lucide.min.js'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            response.close()

    def test_catalog_image_requires_login_and_matches_item_name(self):
        attachments = Path(self.directory.name) / 'attachments'
        attachments.mkdir()
        (attachments / 'Glasses.jpeg').write_bytes(b'fake-jpeg')
        csv_path = Path(self.directory.name) / 'images.csv'
        csv_path.write_text('SmartsheetRowID,Item,Size,Category,Type,Unit,Price,Active,Review Note,modified_item_name,MaterialID\n1,Glasses,,PPE,Hand-out,pair,1.30,TRUE,,Glasses - renamed,PPE01\n', encoding='utf-8')
        app = create_app({'TESTING': True, 'USERNAME': 'demo', 'PASSWORD': 'test-password', 'SECRET_KEY': 'test-secret', 'CATALOG_CSV_PATH': str(csv_path), 'CATALOG_ATTACHMENTS_PATH': str(attachments), 'CART_STORAGE_PATH': str(Path(self.directory.name) / 'carts'), 'RATELIMIT_ENABLED': False})
        client = app.test_client()
        self.assertEqual(client.get('/catalog-images/Glasses.jpeg').status_code, 401)
        self.assertEqual(client.post('/api/login', json={'username': 'demo', 'password': 'test-password'}).status_code, 200)
        product = client.get('/api/catalog').json['products'][0]
        self.assertEqual(product['name'], 'Glasses')
        self.assertEqual(product['image'], '/catalog-images/Glasses.jpeg')
        image_response = client.get(product['image'])
        self.assertEqual(image_response.data, b'fake-jpeg')
        image_response.close()
        self.assertEqual(client.get('/catalog-images/../.env').status_code, 404)

    def test_organization_logo_is_served_from_configured_path(self):
        logo_path = Path(self.directory.name) / 'Eagle.jpg'
        logo_path.write_bytes(b'logo-image')
        app = create_app({'TESTING': True, 'USERNAME': 'demo', 'PASSWORD': 'test-password', 'SECRET_KEY': 'test-secret', 'CATALOG_CSV_PATH': str(self.path), 'ORG_LOGO': str(logo_path), 'RATELIMIT_ENABLED': False})
        response = app.test_client().get('/organization-logo')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b'logo-image')
        response.close()

    def test_login_rate_limit_returns_json(self):
        app = create_app({'TESTING': True, 'USERNAME': 'demo', 'PASSWORD': 'test-password', 'SECRET_KEY': 'test-secret', 'CATALOG_CSV_PATH': str(self.path)})
        client = app.test_client()
        for _attempt in range(20):
            self.assertEqual(client.post('/api/login', json={'username': 'demo', 'password': 'wrong'}).status_code, 401)
        response = client.post('/api/login', json={'username': 'demo', 'password': 'wrong'})
        self.assertEqual(response.status_code, 429)
        self.assertIn('Too many login attempts', response.json['error'])

    def test_multiple_users_and_cross_device_carts(self):
        users = Path(self.directory.name) / 'users.csv'
        users.write_text('userid,name,username,password\nuser-1,Alice,alice,password-one\nuser-2,Bob,bob,password-two\n', encoding='utf-8')
        config = {'TESTING': True, 'SECRET_KEY': 'test-secret', 'CATALOG_CSV_PATH': str(self.path), 'USERS_CSV_PATH': str(users), 'CART_STORAGE_PATH': str(Path(self.directory.name) / 'carts'), 'RATELIMIT_ENABLED': False}
        app = create_app(config)
        alice = app.test_client()
        other_device = app.test_client()
        bob = app.test_client()
        self.assertEqual(alice.get('/api/cart').status_code, 401)
        self.assertEqual(alice.post('/api/login', json={'username': 'alice', 'password': 'password-one'}).json['userId'], 'user-1')
        self.assertEqual(bob.post('/api/login', json={'username': 'bob', 'password': 'password-two'}).json['userId'], 'user-2')
        product_id = alice.get('/api/catalog').json['products'][0]['id']
        self.assertEqual(alice.post('/api/cart', json={'productId': product_id, 'delta': 1}, headers={'X-Cart-User': 'user-2'}).status_code, 409)
        self.assertEqual(alice.post('/api/cart', json={'productId': 'missing', 'delta': 1}, headers={'X-Cart-User': 'user-1'}).status_code, 400)
        self.assertEqual(alice.post('/api/cart', json={'productId': product_id, 'delta': 1}, headers={'X-Cart-User': 'user-1'}).json['cart'], {product_id: 1})
        self.assertEqual(bob.get('/api/cart').json['cart'], {})

        self.assertEqual(other_device.post('/api/login', json={'username': 'alice', 'password': 'password-one'}).status_code, 200)
        self.assertEqual(other_device.get('/api/cart').json['cart'], {product_id: 1})
        alice.post('/api/logout')
        self.assertEqual(alice.get('/api/cart').status_code, 401)
        self.assertEqual(alice.post('/api/login', json={'username': 'alice', 'password': 'password-one'}).status_code, 200)
        self.assertEqual(alice.get('/api/cart').json['cart'], {product_id: 1})
        restarted = create_app(config).test_client()
        restarted.post('/api/login', json={'username': 'alice', 'password': 'password-one'})
        self.assertEqual(restarted.get('/api/cart').json['cart'], {product_id: 1})

        def add_from_device(_index):
            client = app.test_client()
            client.post('/api/login', json={'username': 'alice', 'password': 'password-one'})
            return client.post('/api/cart', json={'productId': product_id, 'delta': 1}, headers={'X-Cart-User': 'user-1'}).status_code

        with ThreadPoolExecutor(max_workers=5) as executor:
            self.assertEqual(list(executor.map(add_from_device, range(10))), [200] * 10)
        self.assertEqual(alice.get('/api/cart').json['cart'], {product_id: 11})
        self.assertEqual(bob.get('/api/cart').json['cart'], {})

    def test_password_hash_and_storage_failure(self):
        users = Path(self.directory.name) / 'hashed-users.csv'
        users.write_text(f'userid,name,username,password\nuser-1,Alice,alice,{generate_password_hash("secret-password")}\n', encoding='utf-8')
        app = create_app({'TESTING': True, 'SECRET_KEY': 'test-secret', 'CATALOG_CSV_PATH': str(self.path), 'USERS_CSV_PATH': str(users), 'CART_STORAGE_PATH': str(self.path), 'RATELIMIT_ENABLED': False})
        client = app.test_client()
        self.assertEqual(client.post('/api/login', json={'username': 'alice', 'password': 'wrong'}).status_code, 401)
        self.assertEqual(client.post('/api/login', json={'username': 'alice', 'password': 'secret-password'}).status_code, 200)
        with self.assertLogs(app.logger, level='ERROR'):
            self.assertEqual(client.get('/api/cart').status_code, 503)


if __name__ == '__main__':
    unittest.main()