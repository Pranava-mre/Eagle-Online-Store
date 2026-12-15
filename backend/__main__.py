import os

from dotenv import dotenv_values
from waitress import serve

from backend.app import ROOT, create_app

values = dotenv_values(ROOT / '.env')
port = int(os.environ.get('PORT') or values.get('PORT') or 8000)
app = create_app()
print(f'Store available on port {port}', flush=True)
serve(app, host='0.0.0.0', port=port)