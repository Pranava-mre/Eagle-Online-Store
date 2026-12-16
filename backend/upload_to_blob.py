"""One-off helper that uploads existing local files to Azure Blob Storage.

Usage (all options are optional; pass the ones you need):
  python -m backend.upload_to_blob --catalog FILE.csv --mapping FILE.csv --attachments FOLDER
      --users users.csv --logo Logos/Eagle.jpg --carts data/carts --order-submissions data/order_submissions
"""
import argparse
import logging
import mimetypes
import os
from pathlib import Path

from dotenv import dotenv_values

from backend.blob_storage import (
    ATTACHMENTS_BLOB_FOLDER,
    CARTS_BLOB_FOLDER,
    CATALOG_BLOB_NAME,
    MATERIAL_MAPPING_BLOB_NAME,
    ORDER_SUBMISSIONS_BLOB_FOLDER,
    BlobStorage,
)
from backend.images import IMAGE_EXTENSIONS

ROOT = Path(__file__).resolve().parent.parent


def setting(values, key):
    return os.environ.get(key) or values.get(key) or ''


def json_files(folder):
    return [path for path in sorted(folder.iterdir()) if path.is_file() and path.suffix == '.json']


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--catalog', type=Path, help='Local catalog CSV.')
    parser.add_argument('--mapping', type=Path, help='Local material mapping CSV.')
    parser.add_argument('--attachments', type=Path, help='Local folder of catalog images.')
    parser.add_argument('--users', type=Path, help='Local users CSV (uploaded as the USERS_CSV_BLOB blob).')
    parser.add_argument('--logo', type=Path, help='Local organization logo (uploaded as the ORG_LOGO blob).')
    parser.add_argument('--carts', type=Path, help='Local carts folder (data/carts).')
    parser.add_argument('--order-submissions', type=Path, help='Local order submission folder (data/order_submissions).')
    args = parser.parse_args()
    if not any(vars(args).values()):
        parser.error('Specify at least one file or folder to upload.')
    for option in ('catalog', 'mapping', 'users', 'logo'):
        if getattr(args, option) and not getattr(args, option).is_file():
            parser.error(f'--{option}: file not found: {getattr(args, option)}')
    for option in ('attachments', 'carts', 'order_submissions'):
        if getattr(args, option) and not getattr(args, option).is_dir():
            parser.error(f'--{option.replace("_", "-")}: folder not found: {getattr(args, option)}')
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    values = dotenv_values(ROOT / '.env')
    storage = BlobStorage(
        setting(values, 'AZURE_STORAGE_CONNECTION_STRING'),
        setting(values, 'AZURE_STORAGE_CONTAINER'),
        setting(values, 'AZURE_BLOB_PREFIX'),
    )
    uploads = []
    if args.catalog:
        uploads.append((args.catalog, CATALOG_BLOB_NAME))
    if args.mapping:
        uploads.append((args.mapping, MATERIAL_MAPPING_BLOB_NAME))
    if args.users:
        users_blob = setting(values, 'USERS_CSV_BLOB')
        if not users_blob:
            parser.error('Set USERS_CSV_BLOB (for example users.csv) before uploading the users CSV.')
        uploads.append((args.users, users_blob))
    if args.logo:
        logo_blob = setting(values, 'ORG_LOGO')
        if not logo_blob:
            parser.error('Set ORG_LOGO to the logo blob name (for example Logos/Eagle.jpg) before uploading the logo.')
        uploads.append((args.logo, logo_blob))
    if args.attachments:
        uploads += [
            (path, f'{ATTACHMENTS_BLOB_FOLDER}/{path.name}')
            for path in sorted(args.attachments.iterdir())
            if path.is_file() and path.suffix.casefold() in IMAGE_EXTENSIONS
        ]
    if args.carts:
        uploads += [(path, f'{CARTS_BLOB_FOLDER}/{path.name}') for path in json_files(args.carts)]
    if args.order_submissions:
        uploads += [(path, f'{ORDER_SUBMISSIONS_BLOB_FOLDER}/{path.name}') for path in json_files(args.order_submissions)]
    for path, blob_name in uploads:
        content_type = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
        storage.write_bytes(blob_name, path.read_bytes(), content_type)
        logging.info('Uploaded %s -> %s', path, storage.blob_name(blob_name))
    logging.info('Uploaded %d file(s).', len(uploads))


if __name__ == '__main__':
    main()
