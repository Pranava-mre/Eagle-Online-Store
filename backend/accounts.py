import csv
import hmac

from werkzeug.security import check_password_hash



def load_accounts(source):
    """Parse accounts from an open text stream."""
    with source:
        reader = csv.DictReader(source)

        required_fields = ('userid', 'name', 'username', 'password')

        if not reader.fieldnames or not set(required_fields).issubset(reader.fieldnames):
            raise ValueError(
                'User CSV must have userid,name,username,password headers.'
            )

        accounts = []
        user_ids = set()
        usernames = set()

        for row in reader:
            row_number = reader.line_num

            # Skip empty rows
            if not any(
                (value or '').strip()
                for value in row.values()
                if isinstance(value, str)
            ):
                continue

            # Extract mandatory fields
            account = {
                key: (row.get(key) or '').strip()
                for key in required_fields
            }

            # Validate missing fields
            missing_fields = [
                key for key, value in account.items()
                if not value
            ]

            if missing_fields:
                raise ValueError(
                    f"CSV row {row_number}: Missing fields: "
                    f"{', '.join(missing_fields)}"
                )

            # Validate duplicate user ID
            if account['userid'] in user_ids:
                raise ValueError(
                    f"CSV row {row_number}: Duplicate userid "
                    f"'{account['userid']}'"
                )

            # Validate duplicate username
            if account['username'].casefold() in usernames:
                raise ValueError(
                    f"CSV row {row_number}: Duplicate username "
                    f"'{account['username']}'"
                )

            # Extract optional role
            account['role'] = (row.get('role') or '').strip()

            user_ids.add(account['userid'])
            usernames.add(account['username'].casefold())
            accounts.append(account)

        return accounts



def authenticate(accounts, username, password):
    for account in accounts:
        if hmac.compare_digest(account['username'].encode(), username.encode()):
            stored = account['password']
            valid = check_password_hash(stored, password) if stored.startswith(('scrypt:', 'pbkdf2:')) else hmac.compare_digest(stored.encode(), password.encode())
            if valid:
                return account
    return None