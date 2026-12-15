import os
import csv
import base64
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from dotenv import dotenv_values
from flask import Flask, jsonify, request, send_file, send_from_directory, session
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from filelock import Timeout
from backend.accounts import authenticate, load_accounts
from backend.catalog import load_catalog
from backend.cart_store import CartStore
from backend.images import find_item_image, index_item_images
from backend.order_submissions import OrderSubmissionStore
from backend.order_pdf import create_order_pdf
from backend.smartsheet import (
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


def create_app(config=None):
    values = dotenv_values(ROOT / '.env')
    app = Flask(__name__, static_folder=None)
    app.config.update(
        USERNAME=os.environ.get('STORE_USERNAME') or values.get('STORE_USERNAME') or values.get('USERNAME'),
        PASSWORD=os.environ.get('STORE_PASSWORD') or values.get('STORE_PASSWORD') or values.get('PASSWORD'),
        SECRET_KEY=os.environ.get('SESSION_SECRET') or values.get('SESSION_SECRET'),
        CATALOG_CSV_PATH=os.environ.get('CATALOG_CSV_PATH') or values.get('CATALOG_CSV_PATH') or 'EagleEquipmentandConsumables.csv',
        CATALOG_ATTACHMENTS_PATH=os.environ.get('CATALOG_ATTACHMENTS_PATH') or values.get('CATALOG_ATTACHMENTS_PATH'),
        ORG_LOGO=os.environ.get('ORG_LOGO') or values.get('ORG_LOGO'),
        USERS_CSV_PATH=os.environ.get('USERS_CSV_PATH') or values.get('USERS_CSV_PATH'),
        CART_STORAGE_PATH=os.environ.get('CART_STORAGE_PATH') or values.get('CART_STORAGE_PATH') or 'data/carts',
        SMARTSHEET_ACCESS_TOKEN=os.environ.get('SMARTSHEET_ACCESS_TOKEN') or values.get('SMARTSHEET_ACCESS_TOKEN'),
        SMARTSHEET_TRANSACTIONS_SHEET_ID=os.environ.get('SMARTSHEET_TRANSACTIONS_SHEET_ID') or values.get('SMARTSHEET_TRANSACTIONS_SHEET_ID'),
        SMARTSHEET_TRANSACTION_INDEX_SHEET_ID=os.environ.get('SMARTSHEET_TRANSACTION_INDEX_SHEET_ID') or values.get('SMARTSHEET_TRANSACTION_INDEX_SHEET_ID'),
        SMARTSHEET_TRANSACTIONS_SHEET_IDS=os.environ.get('SMARTSHEET_TRANSACTIONS_SHEET_IDS') or values.get('SMARTSHEET_TRANSACTIONS_SHEET_IDS'),
        MATERIAL_MAPPING_CSV_PATH=os.environ.get('MATERIAL_MAPPING_CSV_PATH') or values.get('MATERIAL_MAPPING_CSV_PATH') or 'permanent_material_mapping.csv',
        ORDER_SUBMISSION_STORAGE_PATH=os.environ.get('ORDER_SUBMISSION_STORAGE_PATH') or values.get('ORDER_SUBMISSION_STORAGE_PATH') or 'data/order_submissions',
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',
        SESSION_COOKIE_SECURE=(os.environ.get('SESSION_COOKIE_SECURE') or values.get('SESSION_COOKIE_SECURE', '')).lower() == 'true',
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAX_CONTENT_LENGTH=10 * 1024,
    )
    if config:
        app.config.update(config)
    if not all(app.config.get(key) for key in ('SECRET_KEY', 'CATALOG_CSV_PATH', 'CART_STORAGE_PATH')) or not (app.config.get('USERS_CSV_PATH') or (app.config.get('USERNAME') and app.config.get('PASSWORD'))):
        raise RuntimeError('Set SESSION_SECRET and either USERS_CSV_PATH or USERNAME and PASSWORD.')

    def resolve_path(value):
        path = Path(value)
        return path if path.is_absolute() else ROOT / path

    def configured_accounts():
        if app.config.get('USERS_CSV_PATH'):
            return load_accounts(resolve_path(app.config['USERS_CSV_PATH']))
        return [{'userid': 'legacy-account', 'name': app.config['USERNAME'], 'username': app.config['USERNAME'], 'password': app.config['PASSWORD']}]

    cart_store = CartStore(resolve_path(app.config['CART_STORAGE_PATH']))
    order_submission_store = OrderSubmissionStore(resolve_path(app.config['ORDER_SUBMISSION_STORAGE_PATH']))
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

    @app.get('/api/catalog')
    def catalog():
        nonlocal catalog_image_names
        try:
            if not current_user():
                return jsonify(error='Please sign in.'), 401
            path = Path(app.config['CATALOG_CSV_PATH'])
            data = load_catalog(path if path.is_absolute() else ROOT / path)
            attachment_path = app.config.get('CATALOG_ATTACHMENTS_PATH')
            image_index = index_item_images(resolve_path(attachment_path)) if attachment_path else {}
            catalog_image_names = set(image_index.values())
            for product in data['products']:
                filename = find_item_image(product.pop('image_name', product['name']), image_index)
                product['image'] = f'/catalog-images/{quote(filename, safe="")}' if filename else ''
            return jsonify(data)
        except (OSError, UnicodeError, csv.Error, ValueError):
            app.logger.exception('Could not load catalog')
            return jsonify(error='The catalog could not be loaded. Check the CSV file and try again.'), 503

    @app.get('/catalog-images/<path:filename>')
    def catalog_image(filename):
        if not current_user():
            return jsonify(error='Please sign in.'), 401
        if Path(filename).name != filename or filename not in catalog_image_names:
            return jsonify(error='Image not found.'), 404
        attachment_path = app.config.get('CATALOG_ATTACHMENTS_PATH')
        if not attachment_path:
            return jsonify(error='Image not found.'), 404
        return send_from_directory(resolve_path(attachment_path), filename, conditional=True)

    @app.get('/organization-logo')
    def organization_logo():
        logo_path = app.config.get('ORG_LOGO')
        if not logo_path:
            return '', 404
        path = resolve_path(logo_path)
        if not path.is_file():
            return '', 404
        response = send_file(path, conditional=True, max_age=3600)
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
            catalog_data = load_catalog(resolve_path(app.config['CATALOG_CSV_PATH']))
            if not any(product['id'] == data['productId'] for product in catalog_data['products']):
                return jsonify(error='Item is no longer available.'), 400
            return jsonify(cart=cart_store.change(user['userid'], data['productId'], data['delta']), userId=user['userid'])
        except (OSError, UnicodeError, csv.Error, ValueError, Timeout):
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
            catalog_data = load_catalog(resolve_path(app.config['CATALOG_CSV_PATH']))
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
            logo_path = resolve_path(app.config['ORG_LOGO']) if app.config.get('ORG_LOGO') else None
            pdf_bytes = create_order_pdf(order, category_groups, logo_path=logo_path)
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
                material_mapping = load_material_mapping(resolve_path(app.config['MATERIAL_MAPPING_CSV_PATH']))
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
        except (OSError, UnicodeError, csv.Error, ValueError, Timeout):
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
                except (OSError, ValueError, Timeout):
                    app.logger.exception('All Smartsheet rows were created, but the cart could not be cleared')
                return jsonify(**record['response'], cartCleared=cart_cleared)
        except Timeout:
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