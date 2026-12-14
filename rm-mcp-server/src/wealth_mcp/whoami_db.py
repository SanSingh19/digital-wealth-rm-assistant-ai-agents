from wealth_mcp import db
from wealth_mcp.config import Settings

settings = Settings.from_env()
print("sqlite:", settings.sqlite_path)
print("rm:", repr(settings.default_rm_id))

with db.connect(settings) as conn:
    rows = conn.execute(
        "SELECT rm_id, client_code, name FROM clients ORDER BY client_code"
    ).fetchall()

for row in rows:
    print(tuple(row))
