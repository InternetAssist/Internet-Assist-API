from dotenv import load_dotenv
load_dotenv()

from app import create_app, require_app_env  # noqa: E402

require_app_env()
app = create_app()
