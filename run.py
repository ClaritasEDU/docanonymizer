"""Entry point. `python run.py` starts the local app and prints the link to open."""

import sys

from app.config import PORT
from app.server import create_app

if __name__ == "__main__":
    app = create_app()
    link = f"http://127.0.0.1:{PORT}/open?t={app.extensions['docanon_gate'].launch}"
    # The terminal only - never the log file. The link is the key to this run.
    print(f"\n  Open this link in your browser. It works until you stop the app:\n\n  {link}\n", flush=True)
    if "--open" in sys.argv:
        import webbrowser
        webbrowser.open(link)
    app.run(host="127.0.0.1", port=PORT, debug=False)
