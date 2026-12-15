"""Punto de entrada: carga .env y arranca Flask."""
import os
from pathlib import Path

# Cargar .env manualmente (sin dependencias extra)
env_file = Path(__file__).parent / ".env"
if env_file.exists():
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), val)

from app import create_app

app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("FLASK_PORT", 8765))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    print(f"\n  Auditoría GCI corriendo en http://127.0.0.1:{port}\n")
    app.run(host="127.0.0.1", port=port, debug=debug)
