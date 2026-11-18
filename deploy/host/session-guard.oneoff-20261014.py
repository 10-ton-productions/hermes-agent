import sqlite3
import json
db = sqlite3.connect("/docker/ff-hermes/data/state.db")
new = "custom:ordica---frame-forge"
rows = db.execute("SELECT id, model_config FROM sessions").fetchall()
u = 0
for i, c in rows:
    if not c or "openai-api" not in c or "ff-gateway" not in c:
        continue
    d = json.loads(c)
    d["provider"] = new
    d["api_mode"] = "chat_completions"
    db.execute("UPDATE sessions SET model_config = ? WHERE id = ?", (json.dumps(d), i))
    u += 1
db.commit()
print("session-guard fixed:", u)

