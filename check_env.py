import os
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"), override=True)

def masked(value):
    """Show just enough to recognise a value, never the whole thing."""
    if not value:
        return "MISSING"
    if len(value) <= 6:
        return "*" * len(value)
    return f"{value[:3]}...{value[-2:]} ({len(value)} characters)"

for name in ["CAPITAL_API_KEY", "CAPITAL_IDENTIFIER",
             "CAPITAL_PASSWORD", "CAPITAL_ACCOUNT_NAME"]:
    print(f"{name}: {masked(os.getenv(name))}")
