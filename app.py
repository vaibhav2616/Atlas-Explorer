"""Entrypoint for AtlasPin OSM Explorer.

Run with:
    python app.py
"""

import os
import uvicorn
from main import app


def main() -> None:
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    print(f"AtlasPin OSM Explorer running at http://{host}:{port}")
    print(f"Interactive Swagger docs at http://{host}:{port}/docs")
    uvicorn.run(app, host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
