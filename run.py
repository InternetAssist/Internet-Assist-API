from dotenv import load_dotenv
load_dotenv()

from app import create_app  # noqa: E402
app = create_app()
if __name__ == "__main__":
    # Local development only: bind to this machine, never all interfaces --
    # debug mode exposes the interactive Werkzeug debugger.
    app.run(host="127.0.0.1", port=8000, debug=True)
