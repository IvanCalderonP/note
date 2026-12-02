import os
from pathlib import Path

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)

DB_DSN = make_conninfo(
    host=os.getenv("DB_HOST", "postgres13"),
    port=os.getenv("DB_PORT", "5432"),
    dbname=os.getenv("DB_DATABASE", "notion_vc"),
    user=os.getenv("DB_USERNAME", "admin"),
    password=os.getenv("DB_PASSWORD", ""),
)

UPLOAD_DIR = BASE_DIR / os.getenv("UPLOAD_DIR", "uploads")
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "20")) * 1024 * 1024
# Tamaño máximo del archivo de importación de Notion (.zip/.md/.csv/.html/.pdf).
MAX_IMPORT_BYTES = int(os.getenv("MAX_IMPORT_MB", "200")) * 1024 * 1024
SESSION_DAYS = 30
