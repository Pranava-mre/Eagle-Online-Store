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
AZURE_STORAGE_CONNECTION_STRING=your_storage_account_connection_string
AZURE_STORAGE_CONTAINER=your_container_name
AZURE_BLOB_PREFIX=optional/folder/prefix
PORT=3000
SESSION_COOKIE_SECURE=false
```

The app keeps no state on the local disk: the catalog, mapping, images, logo, user accounts, carts, and order submission records all live in Azure Blob Storage, so it can run on any machine or App Service instance. Blobs are read directly into memory, so edits to a blob appear on the next page load (user accounts are cached for up to 30 seconds). `AZURE_BLOB_PREFIX` is optional; when set, every blob is read from and written to under that prefix (virtual folder) of the container. The blobs are:

| Resource | Blob name (under `AZURE_BLOB_PREFIX`) | Managed by |
| --- | --- | --- |
| Catalog CSV | `smartsheet_catalog_modified.csv` | You |
| Material mapping CSV | `permanent_material_mapping.csv` | You |
| Catalog images | `Catalog_Images/<Item name>.jpeg` (also `.jpg`, `.png`, `.webp`) | You |
| Organization logo | the name set in `ORG_LOGO`, for example `Logos/Eagle.jpg` | You |
| User accounts CSV | the name set in `USERS_CSV_BLOB`, for example `users.csv` | You |
| Carts | `carts/<hash>.json` | The app |
| Order submission state | `order_submissions/<hash>.json` and `.lock` | The app |

The fixed names are defined in `backend/blob_storage.py`. To upload your existing local files once, run (using the same `.env` settings; each option is optional):

```powershell
python -m backend.upload_to_blob --catalog smartsheet_catalog_modified.csv --mapping permanent_material_mapping.csv --attachments smartsheet_attachments --users users.csv --logo Logos/Eagle.jpg --carts data/carts --order-submissions data/order_submissions
```

Set `ORG_LOGO` to the blob name of the organization logo image. The example catalog (`catalog.example.csv`) contains a small selection from the screenshot, not the complete catalog; upload it under the catalog blob name to try the app. Do not commit or share `.env`: the connection string grants access to the storage account.

## User accounts and carts

Create `users.csv` using `users.example.csv` as a template and upload it to the container. It must have these headers: `userid,name,username,password`. Each user needs a unique, permanent `userid` and unique username. Never reuse a user ID for another person: that would give them the previous user's cart. Set `USERS_CSV_BLOB` to the blob name in `.env`, for example `USERS_CSV_BLOB=users.csv`, and restart the app. If this setting is absent, the old single `USERNAME` / `PASSWORD` login remains available as a temporary compatibility mode. Once `USERS_CSV_BLOB` is set, only the accounts in that CSV can sign in.

For compatibility, the password column accepts plain text, but plain text passwords are unsafe. Prefer Werkzeug password hashes (starting with `scrypt:` or `pbkdf2:`). Generate a hash locally without putting the password in a command or shell history:

```powershell
python -c "from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass('Password: ')))"
```

Paste the generated hash into the user's password column. Keep the CSV private (the container must not allow anonymous access) and do not commit it. The example passwords are placeholders and must be replaced. Removing an account prevents future API access, but a signed session can be replayed until it expires; reusing an ID or rotating credentials alone does not revoke already issued cookies. Set a strong `SESSION_SECRET` and use HTTPS.

Carts are stored in blob storage by user ID, so a user can sign in on another device and retrieve the same cart. Each change is saved server-side; simultaneous updates use optimistic concurrency (ETag conditions) and are retried, so they are not lost, even across several app instances. The cart refreshes when opened or before proceeding to order details, not as a live feed on every open screen. Tabs in the same browser profile share a login; use separate browser profiles for different users. Existing browser-only carts are not migrated because their owners cannot be reliably identified. Catalog item IDs must remain stable for saved items to remain visible.

After setup, start the frontend and backend together with one command:

```powershell
python -m backend
```

Open `http://localhost:3000` (or the configured port). The Python app does not require Node.js or npm. The previous Node files are retained for reference and are not used by the Python app.

## Equipment requests

Add items to the cart, select **Next: Order details**, and enter the foreman, project, date needed, notes, and pickup or delivery details. The project options in `frontend/index.html` are examples and should be replaced with your project list. **Submit order** creates the Index Sheet row, attaches a server-generated PDF of the order to that Index row, then creates rows in applicable transaction sheets. The PDF attachment is added only to the Index Sheet. The cart is cleared only after all required Smartsheet writes are confirmed. If attachment status is uncertain, check the Index row’s attachments before retrying to avoid duplicate files. **Print / Save PDF** remains a separate browser print action and does not submit or clear the cart.

Configure `SMARTSHEET_ACCESS_TOKEN`, `SMARTSHEET_TRANSACTION_INDEX_SHEET_ID`, and comma-separated `SMARTSHEET_TRANSACTIONS_SHEET_IDS` in `.env` or the deployment environment. The permanent material mapping CSV (blob `permanent_material_mapping.csv`) is the authoritative MaterialID-to-sheet-column mapping. The order submission records (stored as blobs) track created rows and safely resume definite failures; a blob-based lock stops two requests from processing the same submission at once. The app reads the auto-generated Request # from the new Index Sheet row and writes that exact value to the writable text Request # column in each applicable transaction sheet. Formula-managed Request and Order Summary columns remain untouched; the Index Sheet receives the complete Requested Order Summary.

## Catalog

The app supports the SmartSheet export in `smartsheet_catalog_with_material_ids.csv` (stored in Azure as `smartsheet_catalog_modified.csv`). Its required columns are `Item`, `Category`, `Unit`, `Price`, `Active`, and `MaterialID`; `Size` and `Type` are also displayed when present. `Item` is the display name and image filename base, `Category` groups products, and `MaterialID` is the stable product/cart ID. Rows with `Active=FALSE` are skipped. Material IDs must be present and unique for active rows. Configure `AZURE_STORAGE_CONNECTION_STRING`, `AZURE_STORAGE_CONTAINER`, and `AZURE_BLOB_PREFIX` to select the blob location of this file and the image folder (`Catalog_Images/`). Matching is case-insensitive on the Item filename with `.jpeg`, `.jpg`, `.png`, or `.webp`; Windows-invalid filename characters are tried as underscores. Products without a matching image use the package icon. Images are served only to signed-in users. If using the older catalog format, the legacy six-column parser is also supported:

```csv
Item,Category,Unit,Price,Secondary Unit,Price
Glasses - Clear,PPE - General,pair,1.30,box,15.60
Respirator - Full Face,PPE - General,ea,,,
```

Item, Category, and Unit are required. Prices may include `$`; quote values containing commas. Every category appears in the category list, and all its items appear together regardless of price. Provide both Secondary Unit and the second Price, or leave both blank. Secondary units appear as separate options with independent quantities. Incomplete secondary options are unavailable and displayed in catalog warnings; duplicate names in a category are shown separately with a warning to check their prices. For duplicate rows, changing prices or reordering entries may change their cart identities. Changing an item's name or category also changes its cart identity. Search within a category includes all its products; search from the category list includes all products. Reload the page after editing the CSV to see changes. Malformed prices produce a catalog error.

### Refreshing the catalog from Smartsheet

`POST /api/catalog/refresh` (no request body) finds catalog rows that were added to the Smartsheet catalog sheet (`SMARTSHEET_CATALOG_SHEET_ID`) and synchronizes each one. It is meant to be called only by an automation such as Power Automate: the website has no button or code that calls it, and signed-in website sessions are **not** accepted. Callers must send the secret in an `X-API-Key` header that matches `CATALOG_REFRESH_API_KEY`; if that setting is empty the endpoint is disabled (HTTP 503).

1. A row is new when its `SmartsheetRowID` is not yet in the catalog CSV blob. Catalog columns are found by title, so the sheet needs `Item`, `Category`, `Unit`, `Active`, and `Category Codes Numbered Helper` (used as `MaterialID`).
2. `modified_item_name` is `Item (Size - Size) (Unit)`, omitting the size part when there is no size.
3. A text column with that name is added to the **last** sheet in `SMARTSHEET_TRANSACTIONS_SHEET_IDS`, starting at column index 13 (several new items keep their order). An existing column with the same name is reused; nothing is created if the sheet is at the 400-column limit.
4. The column is added to the material mapping CSV, and the row's Smartsheet attachments are copied to `Catalog_Images/` as `<Item>.<ext>`, `<Item>_2.<ext>`, and so on (same convention as the original download; existing images are never overwritten, and a copy that already exists is skipped).
5. The row is appended to the catalog CSV last. An item that fails at any step is not added to the CSV, so the next run retries it and reuses the column, mapping entry, and images already created.

CSV writes keep existing rows, encoding, and line endings, and use Azure blob ETags so a concurrent change is never overwritten. Only one refresh can run at a time (a second call gets HTTP 409). The response lists a summary, one entry per new item, errors, and any changed or removed existing items (reported only, never modified). HTTP status is 200 for success, 207 for partial success, 409 if a refresh is already running, 401 for a missing or wrong key, and 502 when no new item could be synchronized. A large first run may take longer than App Service's 230-second request limit; call it again to continue where it stopped.

#### Calling it from Power Automate

1. **Create a key** and keep it secret: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Set it as the App Setting `CATALOG_REFRESH_API_KEY` on the Web App (and in `.env` for local use), then restart the app.
2. **Create a scheduled cloud flow** (Create > Scheduled cloud flow) with a **Recurrence** trigger, for example every 1 day or every 1 hour.
3. Add an **HTTP** action (premium connector) with:
   - Method: `POST`
   - URI: `https://<your-web-app>.azurewebsites.net/api/catalog/refresh`
   - Headers: `X-API-Key` = your key (store it in a secure environment variable or Key Vault rather than typing it into the flow)
   - Body: empty
   - Settings > Retry policy: `None` (the next scheduled run retries unfinished items), and Timeout `PT4M` (the Web App stops a request after about 230 seconds)
4. Optionally add a **Parse JSON** action on the HTTP body and a **Condition** on `status` (`success`, `partial_success`, `failed`) to send an email or Teams message listing `errors`, and to report `warnings.existing_items_changed` or `warnings.existing_items_missing_from_sheet`.

Example response:

```json
{"status": "success", "message": "Catalog refresh completed.",
 "summary": {"total_catalog_items": 450, "existing_items": 448, "new_items_identified": 2, "items_synchronized": 2,
             "columns_created": 2, "mapping_entries_added": 2, "attachments_uploaded": 3, "failed_items": 0, "catalog_updated": true},
 "processed_items": [{"material_id": "PGE - 007", "modified_item_name": "Gloves - Grey Nylon (Thin Ones) (Size - XXL) (pair)",
                      "sheet_id": "22219402203012", "column_id": "9876543210987654", "column_status": "created", "status": "success"}],
 "errors": [], "warnings": {"existing_items_changed": [], "existing_items_missing_from_sheet": []}}
```

Test it from PowerShell before building the flow:

```powershell
Invoke-RestMethod -Method Post -Uri https://<your-web-app>.azurewebsites.net/api/catalog/refresh -Headers @{ 'X-API-Key' = '<your key>' }
```

## Azure App Service

The app stores nothing on the web app's disk, so it needs no persistent file share and can run on more than one instance. Set these App Settings (they take precedence over `.env`, which is not deployed): `SESSION_SECRET`, `AZURE_STORAGE_CONNECTION_STRING`, `AZURE_STORAGE_CONTAINER`, `AZURE_BLOB_PREFIX`, `ORG_LOGO` (logo blob name), `USERS_CSV_BLOB`, `SESSION_COOKIE_SECURE=true`, `SMARTSHEET_ACCESS_TOKEN`, `SMARTSHEET_TRANSACTION_INDEX_SHEET_ID`, `SMARTSHEET_TRANSACTIONS_SHEET_IDS`, `SMARTSHEET_CATALOG_SHEET_ID`, `CATALOG_REFRESH_API_KEY` (secret; enables the catalog refresh endpoint), and `SCM_DO_BUILD_DURING_DEPLOYMENT=true` (so App Service installs `requirements.txt`). Store the Smartsheet token and the Azure storage connection string as protected secret settings. Keep the container private (no anonymous access) and consider enabling blob soft delete or versioning as a backup for carts and order records. The App Service must be able to reach the storage account (check its firewall/virtual network rules). Set the App Service startup command to:

```text
python -m backend
```

### Deployment with GitHub Actions

`.github/workflows/main_eaglesupplies.yml` (created by the Azure portal's GitHub integration) runs the tests on every push to `main` and, if they pass, deploys the repository to the `EagleSupplies` Web App. Azure builds the dependencies on the server (`SCM_DO_BUILD_DURING_DEPLOYMENT=true`). It authenticates with the repository secret `AZUREAPPSERVICE_PUBLISHPROFILE_...` that the portal created; to rotate it, download a new publish profile (Overview > Get publish profile; requires SCM basic authentication to be enabled) and replace the secret's value. Keep only one deployment workflow, otherwise every push deploys twice.

The server listens on the `PORT` environment variable when supplied, otherwise the `.env` port or 8000. This is a simple shared-login example, not a production-ready commerce system: login rate limiting is per process, signed session cookies can be replayed until they expire even after logout, and the cart does not place orders or process payments. Use appropriate centralized authentication, rate limiting, session revocation, and payment/order handling before public deployment.

## Tests

Run `python -m unittest backend.test_catalog backend.test_app backend.test_cart_store backend.test_images backend.test_smartsheet backend.test_blob_storage backend.test_catalog_refresh`. The tests use an in-memory stand-in for Azure Blob Storage and need no Azure account.