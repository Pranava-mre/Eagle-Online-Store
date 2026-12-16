import csv
import hmac

from werkzeug.security import check_password_hash


def load_accounts(source):
    """Parse accounts from an open text stream (any iterable of CSV lines); the stream is closed afterwards."""
    with source:
        reader = csv.DictReader(source)
        if not reader.fieldnames or set(reader.fieldnames) != {'userid', 'name', 'username', 'password'}:
            raise ValueError('User CSV must have userid,name,username,password headers.')
        accounts = []
        user_ids = set()
        usernames = set()
        for row in reader:
            if not any((value or '').strip() for value in row.values() if isinstance(value, str)):
                continue
            account = {key: (row.get(key) or '').strip() for key in ('userid', 'name', 'username', 'password')}
            if not all(account.values()) or account['userid'] in user_ids or account['username'].casefold() in usernames:
                raise ValueError('User CSV contains missing or duplicate account fields.')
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