import json
import tempfile
from pathlib import Path

from docanon.service import auth
from docanon.service.api import openapi
from tests.service.helpers import make

if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as td:
        app = make(Path(td))
        out = Path(auth.__file__).parent / "openapi.json"
        out.write_text(json.dumps(openapi(app.extensions["docanon"]["api"].routes), indent=1) + "\n")
        app.extensions["docanon"]["stop"].set()
