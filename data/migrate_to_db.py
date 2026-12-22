import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from getpass import getpass
import os

from storage import data_store, excel_store


def main():
    if not data_store.database_url():
        os.environ["DATABASE_URL"] = getpass("Paste the database connection string: ")
    sheets = excel_store.read_sheets()
    with data_store.connect() as conn:
        data_store.create_schema(conn)
        with conn.cursor() as cur:
            for name in data_store.TABLES:
                cur.execute(f'SELECT count(*) FROM "{name}"')
                if cur.fetchone()[0]:
                    sys.exit(f"Table {name} already has data. Nothing was copied.")
            for name in data_store.TABLES:
                df = sheets[name]
                data_store.save_rows(cur, name, df, data_store.KEYS[name])
                print(f"{name}: {len(df)} rows")
    print("Done.")


if __name__ == "__main__":
    main()
