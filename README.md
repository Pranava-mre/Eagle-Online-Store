# Field & Form

A single-process storefront: the Python backend serves the frontend, reads categories and products from a CSV file, and stores each user's cart on the server. No database is required; orders and payments are not processed.

## Local setup

Install Python 3.10 or newer. From this folder in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

If PowerShell prevents activation, use `.\.venv\Scripts\python.exe` in place of `python` in the commands below. If `.env` does not exist, copy `.env.example` to `.env`. Set these values in `.env`:

```dotenv
USERNAME=your_username
PASSWORD=your_password
SESSION_SECRET=a-long-random-secret
CATALOG_CSV_PATH=catalog.example.csv
PORT=3000
SESSION_COOKIE_SECURE=false
```

Set `CATALOG_CSV_PATH` to your own CSV file. Set `ORG_LOGO` to the organization logo image path; relative paths resolve from the project folder and absolute paths are supported. Set `CATALOG_ATTACHMENTS_PATH` to the product image folder. The example catalog contains a small selection from the screenshot, not the complete catalog. Do not commit or share `.env`.

## User accounts and carts

Create `users.csv` outside the public frontend folder, using `users.example.csv` as a template. It must have these headers: `userid,name,username,password`. Each user needs a unique, permanent `userid` and unique username. Never reuse a user ID for another person: that would give them the previous user's cart. Set `USERS_CSV_PATH` to the file in `.env`, for example `USERS_CSV_PATH=users.csv`, and restart the app. If this setting is absent, the old single `USERNAME` / `PASSWORD` login remains available as a temporary compatibility mode. Once `USERS_CSV_PATH` is set, only the accounts in that CSV can sign in.

For compatibility, the password column accepts plain text, but plain text passwords are unsafe. Prefer Werkzeug password hashes (starting with `scrypt:` or `pbkdf2:`). Generate a hash locally without putting the password in a command or shell history:

```powershell
python -c "from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass('Password: ')))"
```

Paste the generated hash into the user's password column. Keep the CSV private, restrict its filesystem permissions, and do not commit it. The example passwords are placeholders and must be replaced. Removing an account prevents future API access, but a signed session can be replayed until it expires; reusing an ID or rotating credentials alone does not revoke already issued cookies. Set a strong `SESSION_SECRET` and use HTTPS.

Set `CART_STORAGE_PATH` to a private, persistent writable directory (default `data/carts`). Carts are stored by user ID, so a user can sign in on another device and retrieve the same cart. Each change is saved server-side; simultaneous updates use file locking. The cart refreshes when opened or before proceeding to order details, not as a live feed on every open screen. Tabs in the same browser profile share a login; use separate browser profiles for different users. Existing browser-only carts are not migrated because their owners cannot be reliably identified. Catalog item IDs must remain stable for saved items to remain visible.

After setup, start the frontend and backend together with one command:

```powershell
python -m backend
```

Open `http://localhost:3000` (or the configured port). The Python app does not require Node.js or npm. The previous Node files are retained for reference and are not used by the Python app.

## Equipment requests

Add items to the cart, select **Next: Order details**, and enter the foreman, project, date needed, notes, and pickup or delivery details. The project options in `frontend/index.html` are examples and should be replaced with your project list. **Submit order** creates the Index Sheet row, attaches a server-generated PDF of the order to that Index row, then creates rows in applicable transaction sheets. The PDF attachment is added only to the Index Sheet. The cart is cleared only after all required Smartsheet writes are confirmed. If attachment status is uncertain, check the Index row’s attachments before retrying to avoid duplicate files. **Print / Save PDF** remains a separate browser print action and does not submit or clear the cart.

Configure `SMARTSHEET_ACCESS_TOKEN`, `SMARTSHEET_TRANSACTION_INDEX_SHEET_ID`, and comma-separated `SMARTSHEET_TRANSACTIONS_SHEET_IDS` in `.env` or the deployment environment. `MATERIAL_MAPPING_CSV_PATH` selects the authoritative MaterialID-to-sheet-column mapping. `ORDER_SUBMISSION_STORAGE_PATH` selects the private, durable directory used to track created rows and safely resume definite failures. The app reads the auto-generated Request # from the new Index Sheet row and writes that exact value to the writable text Request # column in each applicable transaction sheet. Formula-managed Request and Order Summary columns remain untouched; the Index Sheet receives the complete Requested Order Summary.

## Catalog

The app supports the SmartSheet export in `smartsheet_catalog_with_material_ids.csv`. Its required columns are `Item`, `Category`, `Unit`, `Price`, `Active`, and `MaterialID`; `Size` and `Type` are also displayed when present. `Item` is the display name and image filename base, `Category` groups products, and `MaterialID` is the stable product/cart ID. Rows with `Active=FALSE` are skipped. Material IDs must be present and unique for active rows. Configure `CATALOG_CSV_PATH` to select this file and `CATALOG_ATTACHMENTS_PATH` to select the image folder. Matching is case-insensitive on the Item filename with `.jpeg`, `.jpg`, `.png`, or `.webp`; Windows-invalid filename characters are tried as underscores. Products without a matching image use the package icon. Images are served only to signed-in users. If using the older catalog format, the legacy six-column parser is also supported:

```csv
Item,Category,Unit,Price,Secondary Unit,Price
Glasses - Clear,PPE - General,pair,1.30,box,15.60
Respirator - Full Face,PPE - General,ea,,,
```

Item, Category, and Unit are required. Prices may include `$`; quote values containing commas. Every category appears in the category list, and all its items appear together regardless of price. Provide both Secondary Unit and the second Price, or leave both blank. Secondary units appear as separate options with independent quantities. Incomplete secondary options are unavailable and displayed in catalog warnings; duplicate names in a category are shown separately with a warning to check their prices. For duplicate rows, changing prices or reordering entries may change their cart identities. Changing an item's name or category also changes its cart identity. Search within a category includes all its products; search from the category list includes all products. Reload the page after editing the CSV to see changes. Malformed prices produce a catalog error.

## Azure App Service

For a Python App Service, deploy the application and `requirements.txt`, and set these App Settings: `USERS_CSV_PATH`, `CART_STORAGE_PATH`, `ORDER_SUBMISSION_STORAGE_PATH`, `SESSION_SECRET`, `CATALOG_CSV_PATH`, `MATERIAL_MAPPING_CSV_PATH`, `SESSION_COOKIE_SECURE=true`, `SMARTSHEET_ACCESS_TOKEN`, `SMARTSHEET_TRANSACTION_INDEX_SHEET_ID`, and `SMARTSHEET_TRANSACTIONS_SHEET_IDS`. App Settings take precedence over `.env`. Store the Smartsheet token as a protected secret setting. Store the private users CSV, carts, and order submission state outside the public frontend directory, on durable storage with restricted access. Configure persistent writable storage explicitly; temporary container storage is not durable. Run a single application instance unless the shared filesystem has been verified to support the file locks and atomic rename used by the cart and submission stores across all instances; otherwise simultaneous updates can be lost. Back up both data directories. Protect the users CSV and do not include it in public deployment artifacts. The catalog and mapping CSVs must also be accessible to the app. Set the App Service startup command to:

```text
python -m backend
```

The server listens on the `PORT` environment variable when supplied, otherwise the `.env` port or 8000. This is a simple shared-login example, not a production-ready commerce system: login rate limiting is per process, signed session cookies can be replayed until they expire even after logout, and the cart does not place orders or process payments. Use appropriate centralized authentication, rate limiting, session revocation, and payment/order handling before public deployment.

## Tests

Run `python -m unittest backend.test_catalog backend.test_app backend.test_cart_store`.