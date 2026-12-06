import os
import sqlite3
import sys
from typing import Dict, Any, Optional
from sqlalchemy import text

# Import Base from models.base without initializing database engine or dotenv
try:
    from app.models.base import Base
    from app.models import *
except ImportError:
    from backend.app.models.base import Base
    from backend.app.models import *

class SeedExecutionError(RuntimeError):
    """Raised when database seeding fails or dataset cannot be loaded."""
    pass

# Strictly validated whitelist of canonical PS-11 tables
ALLOWED_PS11_TABLES = (
    'currencies', 'languages', 'countries', 'cities', 'users', 'tour_guides', 
    'trips', 'user_preferences', 'itineraries', 'itinerary_items', 
    'proposals', 'trip_members', 'votes', 'user_interactions'
)

REQUIRED_PS11_TABLES = ALLOWED_PS11_TABLES

REQUIRED_PS11_TABLE_COLUMNS = {
    'currencies': {'currency_id', 'iso4217', 'name', 'symbol'},
    'languages': {'language_id', 'bcp47', 'english_name'},
    'countries': {'country_id', 'iso2', 'iso3', 'name'},
    'cities': {'city_id', 'name', 'country_id', 'country_code', 'lat', 'lng'},
    'tour_guides': {'guide_id', 'city_id', 'display_name', 'languages'},
    'users': {'user_id', 'display_name', 'email', 'home_city_id'},
    'trips': {'trip_id', 'owner_user_id', 'title', 'destination_city_id', 'start_date', 'end_date'},
    'user_preferences': {'preference_id', 'user_id', 'preferred_languages'},
    'itineraries': {'itinerary_id', 'trip_id', 'name', 'version'},
    'itinerary_items': {'item_id', 'itinerary_id', 'day_index', 'sort_order', 'item_type', 'title'},
    'proposals': {'proposal_id', 'itinerary_id', 'proposed_by_user_id', 'action', 'title'},
    'trip_members': {'member_id', 'trip_id', 'user_id', 'role'},
    'votes': {'vote_id', 'proposal_id', 'user_id', 'value'},
    'user_interactions': {'interaction_id', 'user_id', 'entity_type', 'entity_id', 'interaction_type'}
}

def seed_database(target_engine=None, dataset_path=None) -> Dict[str, Any]:
    """
    Seeds PS-11 reference data into target database engine with topological ordering
    and repeat-run idempotency.
    Validates source dataset completeness (file non-empty, required tables, required columns)
    prior to any target schema creation or mutation.
    Returns structured results dict or raises SeedExecutionError on failure.
    """
    if dataset_path:
        ps11_db_path = dataset_path
    else:
        ps11_db_path = os.path.join(os.path.dirname(__file__), "..", "data", "PS-11.db")
        if not os.path.exists(ps11_db_path):
            ps11_db_path = os.path.join(os.path.dirname(__file__), "..", "docs", "data", "PS-11.db")

    if not os.path.exists(ps11_db_path):
        err_msg = f"Dataset not found at {ps11_db_path}"
        print(f"[ERR] {err_msg}", flush=True)
        raise SeedExecutionError(err_msg)

    # 1. Reject empty database file before target mutation
    if os.path.getsize(ps11_db_path) == 0:
        err_msg = f"Dataset at {ps11_db_path} is an empty file (0 bytes)"
        print(f"[ERR] {err_msg}", flush=True)
        raise SeedExecutionError(err_msg)

    print(f"Validating source PS-11 dataset from {ps11_db_path}...", flush=True)
    abs_db_path = os.path.abspath(ps11_db_path)
    try:
        src_conn = sqlite3.connect(f"file:{abs_db_path}?mode=ro", uri=True)
        src_cursor = src_conn.cursor()
    except Exception:
        try:
            src_conn = sqlite3.connect(ps11_db_path)
            src_cursor = src_conn.cursor()
        except Exception as e:
            raise SeedExecutionError(f"Failed to open source dataset at {ps11_db_path}: {e}")

    # 2. Check table count >= 1
    try:
        tables = [row[0] for row in src_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
    except Exception as e:
        src_conn.close()
        raise SeedExecutionError(f"Failed to query source dataset tables: {e}")

    if not tables:
        src_conn.close()
        raise SeedExecutionError(f"Source dataset at {ps11_db_path} contains no user tables")

    # 3. Check all 14 required tables present
    missing_tables = [t for t in REQUIRED_PS11_TABLES if t not in tables]
    if missing_tables:
        src_conn.close()
        raise SeedExecutionError(f"Source dataset is missing required canonical tables: {missing_tables}")

    # 4. Check required columns present for each table
    for table, req_cols in REQUIRED_PS11_TABLE_COLUMNS.items():
        try:
            src_cursor.execute(f'PRAGMA table_info("{table}")')
            existing_cols = {row[1] for row in src_cursor.fetchall()}
        except Exception as e:
            src_conn.close()
            raise SeedExecutionError(f"Failed to inspect columns for table '{table}': {e}")
        missing_cols = req_cols - existing_cols
        if missing_cols:
            src_conn.close()
            raise SeedExecutionError(f"Source dataset table '{table}' is missing required columns: {sorted(missing_cols)}")

    # Pre-execution validation passed! Now connect to target engine and create tables
    if target_engine is not None:
        use_engine = target_engine
    else:
        try:
            from app.database import engine
        except ImportError:
            from backend.app.database import engine
        use_engine = engine

    print(f"Creating all tables in database ({use_engine.url.drivername})...", flush=True)
    Base.metadata.create_all(bind=use_engine)

    # Canonical dependency order strictly validated against whitelist
    dependency_order = [
        'currencies', 'languages', 'countries', 'cities', 'users', 'tour_guides', 
        'trips', 'user_preferences', 'itineraries', 'itinerary_items', 
        'proposals', 'trip_members', 'votes', 'user_interactions'
    ]

    tables_to_seed = [t for t in dependency_order if t in tables and t in ALLOWED_PS11_TABLES]
    is_postgres = not str(use_engine.url).startswith("sqlite")
    
    bool_cols = {
        'rtl', 'confirmed', 'is_active', 'is_group_trip', 'tts_supported', 
        'certified', 'is_proposal', 'locked', 'same_age_group_only', 'same_age_only'
    }

    table_results: Dict[str, int] = {}
    errors = []

    try:
        for table in tables_to_seed:
            try:
                src_cursor.execute(f'SELECT * FROM "{table}"')
                rows = src_cursor.fetchall()
                if not rows:
                    table_results[table] = 0
                    continue
                
                src_cols = [d[0] for d in src_cursor.description]

                with use_engine.connect() as conn:
                    res = conn.execute(text(f'SELECT * FROM "{table}" LIMIT 0'))
                    target_cols = list(res.keys())

                common_cols = [c for c in src_cols if c in target_cols]
                if not common_cols:
                    table_results[table] = 0
                    continue

                indices = [src_cols.index(c) for c in common_cols]
                cols_str = ', '.join([f'"{c}"' for c in common_cols])
                val_params = ', '.join([f':{c}' for c in common_cols])

                if is_postgres:
                    insert_sql = f'INSERT INTO "{table}" ({cols_str}) VALUES ({val_params}) ON CONFLICT DO NOTHING'
                else:
                    insert_sql = f'INSERT OR IGNORE INTO "{table}" ({cols_str}) VALUES ({val_params})'

                dict_rows = []
                for row in rows:
                    row_dict = {}
                    for i, col_name in enumerate(common_cols):
                        val = row[indices[i]]
                        if is_postgres and col_name in bool_cols and val is not None:
                            val = bool(val)
                        row_dict[col_name] = val
                    dict_rows.append(row_dict)

                chunk_size = 500
                chunk_errors = []
                for i in range(0, len(dict_rows), chunk_size):
                    chunk = dict_rows[i:i+chunk_size]
                    try:
                        with use_engine.begin() as conn:
                            conn.execute(text(insert_sql), chunk)
                    except Exception as chunk_err:
                        chunk_errors.append(str(chunk_err))
                        print(f"  [!] Chunk insert error on '{table}': {chunk_err}", flush=True)

                if chunk_errors:
                    errors.append(f"Table '{table}' had {len(chunk_errors)} chunk error(s)")

                # Verify actual row count in target database
                with use_engine.connect() as conn:
                    current_count = conn.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar()
                table_results[table] = current_count
                print(f"[OK] Seeded {current_count} rows into table '{table}'", flush=True)

            except Exception as e:
                err_msg = f"Error seeding table '{table}': {e}"
                errors.append(err_msg)
                print(f"[ERR] {err_msg}", flush=True)

    finally:
        src_conn.close()

    if errors:
        raise SeedExecutionError(f"Seeding completed with {len(errors)} error(s): {errors}")

    print("SUCCESS: Full PS-11 dataset seeding complete!", flush=True)
    return {
        "success": True,
        "tables": table_results,
        "errors": []
    }

if __name__ == "__main__":
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    try:
        res = seed_database()
        if not res.get("success"):
            sys.exit(1)
    except Exception as exc:
        print(f"FATAL: Seeding failed: {exc}", file=sys.stderr)
        sys.exit(1)
