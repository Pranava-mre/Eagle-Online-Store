import io
import os
import csv
import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from dotenv import dotenv_values
from flask import Flask, jsonify, request, send_file, send_from_directory, session
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from backend.accounts import authenticate, load_accounts
from backend.blob_storage import (
    ATTACHMENTS_BLOB_FOLDER,
    CARTS_BLOB_FOLDER,
    CATALOG_BLOB_NAME,
    MATERIAL_MAPPING_BLOB_NAME,
    ORDER_SUBMISSIONS_BLOB_FOLDER,
    BlobNotFoundError,
    BlobStorage,
    BlobStorageError,
    LockTimeoutError,
)
from backend.catalog import load_catalog
from backend.catalog_refresh import CatalogRefreshError, CatalogRefresher
from backend.jobs_refresh import JobsRefresher
from backend.cart_store import CartStore
from backend.images import find_item_image, index_item_images
from backend.order_submissions import OrderSubmissionStore
from backend.order_pdf import create_order_pdf
from backend.smartsheet import (
    SmartsheetClient,
    SmartsheetError,
    attach_pdf_to_row,
    build_index_sheet_payload,
    build_transaction_sheet_payload,
    generate_requested_order_summary,
    group_materials_by_sheet,
    get_index_request_number,
    load_material_mapping,
    parse_transaction_sheet_ids,
    submit_smartsheet_row,
)

ROOT = Path(__file__).resolve().parent.parent
CATALOG_REFRESH_LOCK_BLOB = 'catalog_refresh.lock'


def create_app(config=None):
    values = dotenv_values(ROOT / '.env')
    app = Flask(__name__, static_folder=None)
    app.config.update(
        USERNAME=os.environ.get('STORE_USERNAME') or values.get('STORE_USERNAME') or values.get('USERNAME'),
        PASSWORD=os.environ.get('STORE_PASSWORD') or values.get('STORE_PASSWORD') or values.get('PASSWORD'),
        SECRET_KEY=os.environ.get('SESSION_SECRET') or values.get('SESSION_SECRET'),
        AZURE_STORAGE_CONNECTION_STRING=os.environ.get('AZURE_STORAGE_CONNECTION_STRING') or values.get('AZURE_STORAGE_CONNECTION_STRING'),
        AZURE_STORAGE_CONTAINER=os.environ.get('AZURE_STORAGE_CONTAINER') or values.get('AZURE_STORAGE_CONTAINER'),
        AZURE_BLOB_PREFIX=os.environ.get('AZURE_BLOB_PREFIX') or values.get('AZURE_BLOB_PREFIX') or '',
        CATALOG_BLOB_NAME=CATALOG_BLOB_NAME,
        MATERIAL_MAPPING_BLOB_NAME=MATERIAL_MAPPING_BLOB_NAME,
        ATTACHMENTS_BLOB_FOLDER=ATTACHMENTS_BLOB_FOLDER,
        ORG_LOGO=os.environ.get('ORG_LOGO') or values.get('ORG_LOGO'),
        USERS_CSV_BLOB=os.environ.get('USERS_CSV_BLOB') or values.get('USERS_CSV_BLOB'),
        ACCOUNTS_CACHE_SECONDS=30,
        CARTS_BLOB_FOLDER=CARTS_BLOB_FOLDER,
        ORDER_SUBMISSIONS_BLOB_FOLDER=ORDER_SUBMISSIONS_BLOB_FOLDER,
        SMARTSHEET_ACCESS_TOKEN=os.environ.get('SMARTSHEET_ACCESS_TOKEN') or values.get('SMARTSHEET_ACCESS_TOKEN'),
        SMARTSHEET_TRANSACTIONS_SHEET_ID=os.environ.get('SMARTSHEET_TRANSACTIONS_SHEET_ID') or values.get('SMARTSHEET_TRANSACTIONS_SHEET_ID'),
        SMARTSHEET_TRANSACTION_INDEX_SHEET_ID=os.environ.get('SMARTSHEET_TRANSACTION_INDEX_SHEET_ID') or values.get('SMARTSHEET_TRANSACTION_INDEX_SHEET_ID'),
        SMARTSHEET_TRANSACTIONS_SHEET_IDS=os.environ.get('SMARTSHEET_TRANSACTIONS_SHEET_IDS') or values.get('SMARTSHEET_TRANSACTIONS_SHEET_IDS'),
        SMARTSHEET_CATALOG_SHEET_ID=os.environ.get('SMARTSHEET_CATALOG_SHEET_ID') or values.get('SMARTSHEET_CATALOG_SHEET_ID'),
        SMARTSHEET_JOBS_LIST_SHEET_ID=os.environ.get('SMARTSHEET_JOBS_LIST_SHEET_ID') or values.get('SMARTSHEET_JOBS_LIST_SHEET_ID'),
        ACTIVE_EAGLE_JOBS_CSV_BLOB=os.environ.get('ACTIVE_EAGLE_JOBS_CSV_BLOB') or values.get('ACTIVE_EAGLE_JOBS_CSV_BLOB') or 'active_eagle_jobs.csv',
        CATALOG_REFRESH_API_KEY=os.environ.get('CATALOG_REFRESH_API_KEY') or values.get('CATALOG_REFRESH_API_KEY') or '',
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',
        SESSION_COOKIE_SECURE=(os.environ.get('SESSION_COOKIE_SECURE') or values.get('SESSION_COOKIE_SECURE', '')).lower() == 'true',
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAX_CONTENT_LENGTH=10 * 1024,
    )
    if config:
        app.config.update(config)
    if not app.config.get('SECRET_KEY') or not (app.config.get('USERS_CSV_BLOB') or (app.config.get('USERNAME') and app.config.get('PASSWORD'))):
        raise RuntimeError('Set SESSION_SECRET and either USERS_CSV_BLOB or USERNAME and PASSWORD.')
    storage = app.config.get('BLOB_STORAGE')
    if storage is None:
        if not app.config.get('AZURE_STORAGE_CONNECTION_STRING') or not app.config.get('AZURE_STORAGE_CONTAINER'):
            raise RuntimeError('Set AZURE_STORAGE_CONNECTION_STRING and AZURE_STORAGE_CONTAINER (and optionally AZURE_BLOB_PREFIX).')
        storage = BlobStorage(
            app.config['AZURE_STORAGE_CONNECTION_STRING'],
            app.config['AZURE_STORAGE_CONTAINER'],
            app.config['AZURE_BLOB_PREFIX'],
        )
    app.extensions['blob_storage'] = storage

    def attachment_blob_name(filename):
        return f'{app.config["ATTACHMENTS_BLOB_FOLDER"]}/{filename}'

    accounts_cache = {'expires': 0.0, 'accounts': None}

    def configured_accounts():
        if app.config.get('USERS_CSV_BLOB'):
            now = time.monotonic()
            if accounts_cache['accounts'] is None or now >= accounts_cache['expires']:
                accounts_cache['accounts'] = load_accounts(storage.open_text(app.config['USERS_CSV_BLOB']))
                accounts_cache['expires'] = now + app.config['ACCOUNTS_CACHE_SECONDS']
            return accounts_cache['accounts']
        return [{'userid': 'legacy-account', 'name': app.config['USERNAME'], 'username': app.config['USERNAME'], 'password': app.config['PASSWORD']}]

    def load_logo():
        """Return the organization logo bytes, or None if no logo is configured or it cannot be read."""
        if not app.config.get('ORG_LOGO'):
            return None
        try:
            return storage.read_bytes(app.config['ORG_LOGO'])
        except (BlobStorageError, ValueError):
            app.logger.exception('Could not load organization logo blob %s', app.config['ORG_LOGO'])
            return None

    cart_store = CartStore(storage, app.config['CARTS_BLOB_FOLDER'])
    order_submission_store = OrderSubmissionStore(storage, app.config['ORDER_SUBMISSIONS_BLOB_FOLDER'])
    app.extensions['order_submission_store'] = order_submission_store
    catalog_image_names = set()

    def current_user():
        user_id = session.get('user_id')
        if not isinstance(user_id, str):
            return None
        return next((account for account in configured_accounts() if account['userid'] == user_id), None)

    limiter = Limiter(get_remote_address, app=app, storage_uri='memory://')
    app.extensions['login_limiter'] = limiter

    @app.after_request
    def security_headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        if request.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.errorhandler(429)
    def too_many_requests(_error):
        return jsonify(error='Too many login attempts. Please try again later.'), 429

    @app.get('/api/session')
    def current_session():
        try:
            user = current_user()
            return jsonify(authenticated=bool(user), name=user['name'] if user else None, userId=user['userid'] if user else None)
        except (OSError, UnicodeError, csv.Error, ValueError):
            app.logger.exception('Could not load user accounts')
            return jsonify(error='User accounts are unavailable.'), 503

    @app.post('/api/login')
    @limiter.limit('20 per 15 minutes', error_message='Too many login attempts. Please try again later.')
    def login():
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify(error='Incorrect username or password.'), 401
        username = data.get('username')
        password = data.get('password')
        if not isinstance(username, str) or not isinstance(password, str):
            return jsonify(error='Incorrect username or password.'), 401
        try:
            account = authenticate(configured_accounts(), username, password)
        except (OSError, UnicodeError, csv.Error, ValueError):
            app.logger.exception('Could not load user accounts')
            return jsonify(error='User accounts are unavailable.'), 503
        if not account:
            return jsonify(error='Incorrect username or password.'), 401
        session.clear()
        session.permanent = True
        session['user_id'] = account['userid']
        return jsonify(authenticated=True, name=account['name'], userId=account['userid'])

    @app.post('/api/logout')
    def logout():
        session.clear()
        return jsonify(authenticated=False)

    def load_catalog_data():
        return load_catalog(storage.open_text(app.config['CATALOG_BLOB_NAME']))

    @app.get('/api/catalog')
    def catalog():
        nonlocal catalog_image_names
        try:
            if not current_user():
                return jsonify(error='Please sign in.'), 401
            data = load_catalog_data()
            image_index = index_item_images(storage, app.config['ATTACHMENTS_BLOB_FOLDER'])
            catalog_image_names = set(image_index.values())
            for product in data['products']:
                filename = find_item_image(product.pop('image_name', product['name']), image_index)
                product['image'] = f'/catalog-images/{quote(filename, safe="")}' if filename else ''
            return jsonify(data)
        except (OSError, UnicodeError, csv.Error, ValueError):
            app.logger.exception('Could not load catalog')
            return jsonify(error='The catalog could not be loaded. Check the CSV file and try again.'), 503

    def load_active_jobs():
        with storage.open_text(app.config['ACTIVE_EAGLE_JOBS_CSV_BLOB']) as source:
            reader = csv.DictReader(source)

            if not {'Job Name', 'Job Status'}.issubset(reader.fieldnames or []):
                raise ValueError('Invalid jobs CSV headers.')

            return sorted({
                row['Job Name'].strip()
                for row in reader
                if (row.get('Job Name') or '').strip()
                and row['Job Name'].strip().upper() not in ('NA', 'N/A')
                and (row.get('Job Status') or '').strip().upper() == 'A'
            }, key=str.casefold)

    @app.get('/api/jobs')
    def active_jobs():
        if not current_user():
            return jsonify(error='Please sign in.'), 401

        try:
            response = jsonify(jobs=load_active_jobs())
            response.headers['Cache-Control'] = 'no-store'
            return response

        except (OSError, UnicodeError, csv.Error, ValueError):
            app.logger.exception('Could not load active Eagle jobs')
            return jsonify(error='Could not load projects. Please try again.'), 503

    @app.get('/catalog-images/<path:filename>')
    def catalog_image(filename):
        if not current_user():
            return jsonify(error='Please sign in.'), 401
        if Path(filename).name != filename or filename not in catalog_image_names:
            return jsonify(error='Image not found.'), 404
        try:
            blob = storage.download(attachment_blob_name(filename))
        except BlobNotFoundError:
            return jsonify(error='Image not found.'), 404
        except BlobStorageError:
            app.logger.exception('Could not load catalog image %s', filename)
            return jsonify(error='The image could not be loaded.'), 503
        return send_file(
            io.BytesIO(blob.data),
            download_name=filename,
            etag=blob.etag.strip('"') if blob.etag else False,
            last_modified=blob.last_modified,
            conditional=True,
        )

    # @app.post('/api/catalog/refresh')
    # @limiter.limit('60 per hour', error_message='Too many catalog refresh requests. Please try again later.')
    # def refresh_catalog():
    #     # Machine-to-machine endpoint (Power Automate): website sessions are deliberately not accepted.
    #     expected_key = app.config.get('CATALOG_REFRESH_API_KEY')
    #     if not expected_key:
    #         return jsonify(status='failed', message='Catalog refresh is not enabled.'), 503
    #     provided_key = request.headers.get('X-API-Key', '')
    #     if not hmac.compare_digest(hashlib.sha256(provided_key.encode()).digest(), hashlib.sha256(expected_key.encode()).digest()):
    #         return jsonify(status='failed', message='A valid API key is required.'), 401
    #     if not all(app.config.get(key) for key in ('SMARTSHEET_ACCESS_TOKEN', 'SMARTSHEET_CATALOG_SHEET_ID', 'SMARTSHEET_TRANSACTIONS_SHEET_IDS')):
    #         return jsonify(status='failed', message='SmartSheet is not configured for catalog refresh.'), 503
    #     try:
    #         refresher = CatalogRefresher(
    #             storage,
    #             app.config.get('SMARTSHEET_CLIENT') or SmartsheetClient(app.config['SMARTSHEET_ACCESS_TOKEN']),
    #             str(app.config['SMARTSHEET_CATALOG_SHEET_ID']).strip(),
    #             parse_transaction_sheet_ids(app.config['SMARTSHEET_TRANSACTIONS_SHEET_IDS']),
    #             app.config['CATALOG_BLOB_NAME'],
    #             app.config['MATERIAL_MAPPING_BLOB_NAME'],
    #             app.config['ATTACHMENTS_BLOB_FOLDER'],
    #         )
    #         with storage.lock(CATALOG_REFRESH_LOCK_BLOB, ttl=30 * 60, timeout=0):
    #             result = refresher.run()
    #     except LockTimeoutError:
    #         return jsonify(status='failed', message='A catalog refresh is already running. Try again when it has finished.'), 409
    #     except (CatalogRefreshError, SmartsheetError) as error:
    #         app.logger.error('Catalog refresh failed: %s', error)
    #         return jsonify(status='failed', message=str(error)), 502
    #     except BlobStorageError:
    #         app.logger.exception('Catalog refresh could not access Azure Blob Storage')
    #         return jsonify(status='failed', message='Azure Blob Storage is unavailable. Please try again.'), 503
    #     app.logger.info('Catalog refresh %s: %s', result['status'], result['summary'])
    #     return jsonify(result), {'success': 200, 'partial_success': 207}.get(result['status'], 502)

    @app.post('/api/catalog/refresh')
    @limiter.limit('60 per hour', error_message='Too many catalog refresh requests. Please try again later.')
    def refresh_catalog():
        # Machine-to-machine endpoint (Power Automate): website sessions are deliberately not accepted.
        expected_key = app.config.get('CATALOG_REFRESH_API_KEY')
        if not expected_key:
            return jsonify(status='failed', message='Catalog refresh is not enabled.'), 503
        provided_key = request.headers.get('X-API-Key', '')
        if not hmac.compare_digest(hashlib.sha256(provided_key.encode()).digest(), hashlib.sha256(expected_key.encode()).digest()):
            return jsonify(status='failed', message='A valid API key is required.'), 401

        if not app.config.get('SMARTSHEET_ACCESS_TOKEN'):
            return jsonify(status='failed', message='SmartSheet access token is not configured.'), 503

        client = app.config.get('SMARTSHEET_CLIENT') or SmartsheetClient(app.config['SMARTSHEET_ACCESS_TOKEN'])

        try:
            with storage.lock(CATALOG_REFRESH_LOCK_BLOB, ttl=30 * 60, timeout=0):

                # Operation 1: Catalog refresh
                try:
                    if not all(app.config.get(key) for key in ('SMARTSHEET_CATALOG_SHEET_ID', 'SMARTSHEET_TRANSACTIONS_SHEET_IDS')):
                        raise CatalogRefreshError('SmartSheet is not configured for catalog refresh.')

                    refresher = CatalogRefresher(
                        storage,
                        client,
                        str(app.config['SMARTSHEET_CATALOG_SHEET_ID']).strip(),
                        parse_transaction_sheet_ids(app.config['SMARTSHEET_TRANSACTIONS_SHEET_IDS']),
                        app.config['CATALOG_BLOB_NAME'],
                        app.config['MATERIAL_MAPPING_BLOB_NAME'],
                        app.config['ATTACHMENTS_BLOB_FOLDER'],
                    )
                    result = refresher.run()

                except Exception:
                    app.logger.exception('Catalog refresh failed')
                    result = {
                        'status': 'failed',
                        'message': 'Catalog refresh failed. See server logs.',
                        'summary': {},
                    }

                # Operation 2: Eagle jobs refresh
                try:
                    jobs_refresher = JobsRefresher(
                        storage,
                        client,
                        app.config.get('SMARTSHEET_JOBS_LIST_SHEET_ID'),
                        app.config.get('ACTIVE_EAGLE_JOBS_CSV_BLOB'),
                    )
                    jobs_result = jobs_refresher.run()

                except Exception:
                    app.logger.exception('Eagle jobs refresh failed')
                    jobs_result = {
                        'status': 'failed',
                        'message': 'Eagle jobs refresh failed. See server logs.',
                        'csv_updated': False,
                    }

        except LockTimeoutError:
            return jsonify(status='failed', message='A catalog refresh is already running. Try again when it has finished.'), 409
        except BlobStorageError:
            app.logger.exception('Catalog refresh could not access Azure Blob Storage')
            return jsonify(status='failed', message='Azure Blob Storage is unavailable. Please try again.'), 503

        # Combine independent operation results
        catalog_status = result['status']
        jobs_status = jobs_result['status']

        result['catalog_refresh_status'] = catalog_status
        result['jobs_refresh'] = jobs_result

        if catalog_status == 'success' and jobs_status == 'success':
            result['status'] = 'success'
            result['message'] = 'Both refresh operations completed successfully.'
        elif catalog_status == 'failed' and jobs_status == 'failed':
            result['status'] = 'failed'
            result['message'] = 'Both refresh operations failed.'
        else:
            result['status'] = 'partial_success'
            result['message'] = 'Refresh completed with errors.'

        app.logger.info('Catalog refresh %s: %s', catalog_status, result.get('summary', {}))
        app.logger.info('Eagle jobs refresh %s: %s', jobs_status, jobs_result)

        return jsonify(result), {'success': 200, 'partial_success': 207}.get(result['status'], 502)
    @app.get('/organization-logo')
    def organization_logo():
        logo_name = app.config.get('ORG_LOGO')
        if not logo_name:
            return '', 404
        try:
            blob = storage.download(logo_name)
        except BlobNotFoundError:
            return '', 404
        except (BlobStorageError, ValueError):
            app.logger.exception('Could not load organization logo blob %s', logo_name)
            return '', 503
        response = send_file(
            io.BytesIO(blob.data),
            download_name=logo_name.rsplit('/', 1)[-1],
            etag=blob.etag.strip('"') if blob.etag else False,
            last_modified=blob.last_modified,
            conditional=True,
            max_age=3600,
        )
        response.headers['Content-Disposition'] = 'inline'
        return response

    @app.route('/api/cart', methods=['GET', 'POST'])
    def user_cart():
        try:
            user = current_user()
            if not user:
                return jsonify(error='Please sign in.'), 401
            if request.method == 'GET':
                return jsonify(cart=cart_store.read(user['userid']), userId=user['userid'])
            if request.headers.get('X-Cart-User') != user['userid']:
                return jsonify(error='The signed-in account changed. Refresh the page.'), 409
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or not isinstance(data.get('productId'), str) or type(data.get('delta')) is not int or data['delta'] not in (-1, 1):
                return jsonify(error='Invalid cart update.'), 400
            catalog_data = load_catalog_data()
            if not any(product['id'] == data['productId'] for product in catalog_data['products']):
                return jsonify(error='Item is no longer available.'), 400
            return jsonify(cart=cart_store.change(user['userid'], data['productId'], data['delta']), userId=user['userid'])
        except (OSError, UnicodeError, csv.Error, ValueError):
            app.logger.exception('Could not access cart')
            return jsonify(error='Could not access the cart. Please try again.'), 503

    @app.post('/api/orders')
    def submit_order():
        user = current_user()
        if not user:
            return jsonify(error='Please sign in.'), 401
        if request.headers.get('X-Cart-User') != user['userid']:
            return jsonify(error='The signed-in account changed. Refresh the page.'), 409
        data = request.get_json(silent=True)
        fields = ('foreman', 'project', 'neededBy', 'fulfillment', 'notes', 'address')
        if not isinstance(data, dict) or any(not isinstance(data.get(key, ''), str) for key in fields):
            return jsonify(error='Invalid order.'), 400
        order = {key: data.get(key, '').strip() for key in fields}
        order['foreman'] = user['name'].strip()
        if not all(order[key] for key in ('foreman', 'project', 'neededBy')) or order['fulfillment'] not in ('Self-pickup', 'Delivery') or (order['fulfillment'] == 'Delivery' and not order['address']):
            return jsonify(error='Please complete the required order details.'), 400
        try:
            datetime.strptime(order['neededBy'], '%Y-%m-%d')
        except ValueError:
            return jsonify(error='Enter a valid date needed.'), 400
        try:
            submission_id = str(UUID(request.headers.get('Idempotency-Key', '')))
        except (ValueError, AttributeError):
            return jsonify(error='A valid Idempotency-Key is required. Refresh the form and submit again.'), 400
        if not app.config.get('SMARTSHEET_ACCESS_TOKEN') or not app.config.get('SMARTSHEET_TRANSACTION_INDEX_SHEET_ID') or not app.config.get('SMARTSHEET_TRANSACTIONS_SHEET_IDS'):
            return jsonify(error='SmartSheet is not configured.'), 503
        try:
            previous = order_submission_store.read(submission_id)
            if previous and previous.get('complete'):
                if previous.get('userId') != user['userid'] or previous.get('order') != order:
                    return jsonify(error='This submission key is already associated with a different order.'), 409
                current_cart = cart_store.read(user['userid'])
                cart_cleared = not current_cart
                if current_cart == previous.get('quantities'):
                    cart_store.clear(user['userid'])
                    cart_cleared = True
                return jsonify(**previous['response'], cartCleared=cart_cleared)
            quantities = cart_store.read(user['userid'])
            if not quantities:
                return jsonify(error='Your cart is empty.'), 400
            catalog_data = load_catalog_data()
            products_by_id = {product['id']: product for product in catalog_data['products']}
            invalid_ids = [material_id for material_id in quantities if material_id not in products_by_id]
            invalid_quantities = [material_id for material_id, quantity in quantities.items() if type(quantity) is not int or quantity <= 0]
            if invalid_ids or invalid_quantities:
                return jsonify(error='The cart contains unavailable materials or invalid quantities. Refresh the catalog and review your cart.'), 400
            valid_quantities = list(quantities.items())
            summary = generate_requested_order_summary(
                (f'{products_by_id[material_id]["name"]} ({products_by_id[material_id]["unit"]})', quantity)
                for material_id, quantity in valid_quantities
            )
            category_groups = []
            for category in catalog_data['categories']:
                items = [
                    {
                        'name': product['name'],
                        'unit': product['unit'],
                        'size': product.get('size', ''),
                        'quantity': quantities[product['id']],
                    }
                    for product in catalog_data['products']
                    if product['category'] == category['id'] and product['id'] in quantities
                ]
                if items:
                    items.sort(key=lambda item: (item['name'].casefold(), item['unit'].casefold()))
                    category_groups.append({'name': category['name'], 'items': items})
            pdf_bytes = create_order_pdf(order, category_groups, logo_bytes=load_logo())
            if len(pdf_bytes) > 30 * 1024 * 1024:
                return jsonify(error='The generated order PDF exceeds Smartsheet’s 30 MB attachment limit.'), 400
            transaction_sheet_ids = parse_transaction_sheet_ids(app.config['SMARTSHEET_TRANSACTIONS_SHEET_IDS'])
            index_sheet_id = str(app.config['SMARTSHEET_TRANSACTION_INDEX_SHEET_ID']).strip()
            if not index_sheet_id.isdigit() or int(index_sheet_id) <= 0:
                return jsonify(error='SMARTSHEET_TRANSACTION_INDEX_SHEET_ID must be a valid sheet ID.'), 503
            fingerprint_data = {
                'userId': user['userid'],
                'order': order,
                'quantities': valid_quantities,
                'indexSheetId': index_sheet_id,
                'transactionSheetIds': transaction_sheet_ids,
            }
            fingerprint = hashlib.sha256(json.dumps(fingerprint_data, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
            if previous and (previous.get('userId') != user['userid'] or previous.get('fingerprint') != fingerprint):
                return jsonify(error='This submission key is already associated with a different order. Do not retry with edited order details.'), 409
            if previous:
                operations = previous['operations']

            else:
                # Validate the project for new orders
                try:
                    if order['project'] not in load_active_jobs():
                        return jsonify(
                            error='The selected project is no longer active. Please select an active project.'
                        ), 400
                except (OSError, UnicodeError, csv.Error, ValueError):
                    app.logger.exception('Could not validate active project')
                    return jsonify(
                        error='Unable to verify the selected project. Please try again.'
                    ), 503

                material_mapping = load_material_mapping(storage.open_text(app.config['MATERIAL_MAPPING_BLOB_NAME']))
                grouped_materials = group_materials_by_sheet(quantities, material_mapping, transaction_sheet_ids)
                operations = [{
                    'kind': 'index',
                    'sheetId': index_sheet_id,
                    'payload': build_index_sheet_payload(order, summary),
                    'materialCount': len(quantities),
                    'status': 'pending',
                }, {
                    'kind': 'attachment',
                    'sheetId': index_sheet_id,
                    'filename': f'equipment-request-{submission_id}.pdf',
                    'status': 'pending',
                }]
                operations.extend({
                    'kind': 'transaction',
                    'sheetId': sheet_id,
                    'materialColumns': columns,
                    'materialCount': len(columns),
                    'status': 'pending',
                } for sheet_id, columns in grouped_materials.items())
        except SmartsheetError as error:
            return jsonify(error=str(error)), 400
        except BlobStorageError:
            app.logger.exception('Could not read order data from Azure Blob Storage')
            return jsonify(error='The catalog, material mapping, or saved order state could not be loaded. No order was submitted; please try again.'), 503
        except (OSError, UnicodeError, csv.Error, ValueError):
            app.logger.exception('Could not prepare order submission')
            return jsonify(error='Could not prepare the order. Check the mapping CSV and configuration.'), 503

        try:
            with order_submission_store.lock(submission_id):
                record = order_submission_store.read(submission_id)
                if record and (record.get('userId') != user['userid'] or record.get('fingerprint') != fingerprint):
                    return jsonify(error='This submission key is already associated with a different order. Do not retry with edited order details.'), 409
                if not record:
                    record = {
                        'userId': user['userid'],
                        'fingerprint': fingerprint,
                        'order': order,
                        'quantities': quantities,
                        'pdfBase64': base64.b64encode(pdf_bytes).decode('ascii'),
                        'operations': operations,
                        'complete': False,
                    }
                    order_submission_store.write(submission_id, record)

                def submission_result():
                    index_operation = record['operations'][0]
                    return {
                        'index_sheet': {
                            'sheet_id': index_operation['sheetId'],
                            'row_id': index_operation.get('rowId'),
                            'request_number': record.get('requestNumber'),
                            'status': index_operation['status'],
                        },
                        'index_attachment': {
                            'sheet_id': record['operations'][1]['sheetId'],
                            'row_id': index_operation.get('rowId'),
                            'attachment_id': record['operations'][1].get('attachmentId'),
                            'filename': record['operations'][1]['filename'],
                            'status': record['operations'][1]['status'],
                        },
                        'transaction_sheets': [
                            {
                                'sheet_id': operation['sheetId'],
                                'row_id': operation.get('rowId'),
                                'material_count': operation['materialCount'],
                                'status': operation['status'],
                                **({'error': operation['error']} if operation.get('error') else {}),
                            }
                            for operation in record['operations']
                            if operation['kind'] == 'transaction'
                        ],
                    }

                def save_failure(operation, error):
                    operation['status'] = 'ambiguous' if error.ambiguous else 'failed'
                    operation['error'] = str(error)
                    order_submission_store.write(submission_id, record)

                if record.get('complete'):
                    result = submission_result()
                    return jsonify(submitted=True, rowId=result['index_sheet']['row_id'], cartCleared=False, **result)

                in_flight = next((operation for operation in record['operations'] if operation['status'] == 'creating'), None)
                uncertain = next((operation for operation in record['operations'] if operation['status'] == 'ambiguous'), None)
                if in_flight or uncertain:
                    operation = in_flight or uncertain
                    return jsonify(
                        error=f"The {operation['kind']} write to sheet {operation['sheetId']} may already have succeeded. Check that sheet before retrying.",
                        partialResult=submission_result(),
                        retryable=False,
                    ), 409

                index_operation = record['operations'][0]
                if index_operation['status'] != 'succeeded':
                    index_operation['status'] = 'creating'
                    order_submission_store.write(submission_id, record)
                    try:
                        index_operation['rowId'] = submit_smartsheet_row(
                            app.config['SMARTSHEET_ACCESS_TOKEN'], index_operation['sheetId'], index_operation['payload']
                        )
                        index_operation['status'] = 'succeeded'
                        order_submission_store.write(submission_id, record)
                    except SmartsheetError as error:
                        save_failure(index_operation, error)
                        app.logger.error('Smartsheet %s row creation failed for sheet %s: %s', index_operation['kind'], index_operation['sheetId'], error)
                        code = 409 if error.ambiguous else 502
                        return jsonify(error=str(error), partialResult=submission_result(), retryable=not error.ambiguous), code

                if not record.get('requestNumber'):
                    try:
                        record['requestNumber'] = get_index_request_number(
                            app.config['SMARTSHEET_ACCESS_TOKEN'],
                            index_operation['sheetId'],
                            index_operation['rowId'],
                        )
                        order_submission_store.write(submission_id, record)
                    except SmartsheetError as error:
                        app.logger.error('Could not read Request # from Index Sheet row %s: %s', index_operation['rowId'], error)
                        return jsonify(
                            error=f"Index Sheet row {index_operation['rowId']} was created, but its Request # could not be read yet. Retrying is safe.",
                            partialResult=submission_result(),
                            retryable=True,
                        ), 502

                attachment_operation = next(operation for operation in record['operations'] if operation['kind'] == 'attachment')
                if attachment_operation['status'] != 'succeeded':
                    attachment_operation['status'] = 'creating'
                    order_submission_store.write(submission_id, record)
                    try:
                        attachment_operation['attachmentId'] = attach_pdf_to_row(
                            app.config['SMARTSHEET_ACCESS_TOKEN'],
                            attachment_operation['sheetId'],
                            index_operation['rowId'],
                            attachment_operation['filename'],
                            base64.b64decode(record['pdfBase64'], validate=True),
                        )
                        attachment_operation['status'] = 'succeeded'
                        attachment_operation.pop('error', None)
                        order_submission_store.write(submission_id, record)
                    except SmartsheetError as error:
                        save_failure(attachment_operation, error)
                        app.logger.error('Smartsheet PDF attachment failed for Index row %s: %s', index_operation['rowId'], error)
                        return jsonify(
                            error=f"Index Sheet row {index_operation['rowId']} was created, but its PDF attachment {attachment_operation['status']}: {error}.",
                            partialResult=submission_result(),
                            retryable=not error.ambiguous,
                        ), 409 if error.ambiguous else 502

                failures = []
                for operation in record['operations']:
                    if operation['kind'] != 'transaction':
                        continue
                    if operation['status'] == 'succeeded':
                        continue
                    operation['status'] = 'creating'
                    operation['payload'] = build_transaction_sheet_payload(
                        operation['sheetId'],
                        record['order'],
                        operation.get('materialColumns', {}),
                        record['requestNumber'],
                    )
                    order_submission_store.write(submission_id, record)
                    try:
                        operation['rowId'] = submit_smartsheet_row(
                            app.config['SMARTSHEET_ACCESS_TOKEN'], operation['sheetId'], operation['payload']
                        )
                        operation['status'] = 'succeeded'
                        operation.pop('error', None)
                    except SmartsheetError as error:
                        save_failure(operation, error)
                        app.logger.error('Smartsheet %s row creation failed for sheet %s: %s', operation['kind'], operation['sheetId'], error)
                        failures.append(operation)
                        continue
                    order_submission_store.write(submission_id, record)

                if failures:
                    result = submission_result()
                    ambiguous = any(operation['status'] == 'ambiguous' for operation in failures)
                    first_failure = failures[0]
                    return jsonify(
                        error=f"Transaction sheet {first_failure['sheetId']} {first_failure['status']}: {first_failure.get('error', 'write not confirmed')}.",
                        partialResult=result,
                        retryable=not ambiguous,
                    ), 409 if ambiguous else 502

                record['complete'] = True
                result = submission_result()
                record['response'] = {
                    'submitted': True,
                    'rowId': result['index_sheet']['row_id'],
                    **result,
                }
                order_submission_store.write(submission_id, record)
                cart_cleared = False
                try:
                    if cart_store.read(user['userid']) == record['quantities']:
                        cart_store.clear(user['userid'])
                        cart_cleared = True
                except (OSError, ValueError):
                    app.logger.exception('All Smartsheet rows were created, but the cart could not be cleared')
                return jsonify(**record['response'], cartCleared=cart_cleared)
        except LockTimeoutError:
            return jsonify(error='This order submission is already being processed. Wait for it to finish before retrying.'), 409
        except (OSError, UnicodeError, ValueError):
            app.logger.exception('Could not access order submission state')
            return jsonify(error='Could not access saved submission state. Check Smartsheet before retrying.'), 503

    @app.get('/')
    def index():
        return send_from_directory(ROOT / 'frontend', 'index.html')

    @app.get('/<path:filename>')
    def frontend(filename):
        return send_from_directory(ROOT / 'frontend', filename)

    return app