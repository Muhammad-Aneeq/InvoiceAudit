"""HTTP API — module 8 (scope override, recorded like D-1 was for Docker).

FastAPI wrapper around the existing pipeline. Dependency rule: this package
imports the pipeline; nothing in modules 1-5 may ever import it back. The
pipeline stays a library; the API is one of its callers (the CLI is another).
"""

from invoiceaudit.api.app import create_app

__all__ = ["create_app"]
