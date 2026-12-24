"""Connect to the online store.

SQLite by default, so the project runs with nothing installed. Set
``POSTGRES_URL`` (for example a Neon or Supabase connection string) to use
Postgres instead.
"""

import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

from feast import FeatureStore
from feast.repo_config import RepoConfig

from feature_repo.definitions import ALL

STATE_DIR = Path(os.getenv("STATE_DIR", "data/store"))


def postgres_config(url: str) -> Dict[str, Any]:
    parsed = urlparse(url)
    if parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname:
        raise ValueError("POSTGRES_URL must look like postgresql://user:password@host/database")
    # Neon's pooled endpoint rejects the search_path option Feast sends, so use
    # the direct one, which has the same name without "-pooler".
    head, dot, rest = parsed.hostname.partition(".")
    host = head.removesuffix("-pooler") + dot + rest
    local = host in ("localhost", "127.0.0.1", "postgres")
    sslmode = parse_qs(parsed.query).get("sslmode", ["disable" if local else "require"])[0]
    return {
        "type": "postgres",
        "host": host,
        "port": parsed.port or 5432,
        "database": parsed.path.lstrip("/") or "postgres",
        "db_schema": "public",
        "user": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
        "sslmode": sslmode,
    }


def open_store(postgres_url: Optional[str] = None, state_dir: Path = STATE_DIR) -> FeatureStore:
    """Open the feature store, creating its tables if they do not exist."""
    url = postgres_url if postgres_url is not None else os.getenv("POSTGRES_URL", "")
    state_dir = Path(state_dir).resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    online = (
        postgres_config(url) if url else {"type": "sqlite", "path": str(state_dir / "online.db")}
    )
    registry = state_dir / "registry.db"
    store = FeatureStore(
        config=RepoConfig(
            project="fraud",
            provider="local",
            # Feast reads "C:\..." as a URI scheme, so Windows needs file://.
            registry=registry.as_uri() if os.name == "nt" else str(registry),
            online_store=online,
            entity_key_serialization_version=3,
        )
    )
    objects: List[Any] = list(ALL)
    store.apply(objects)
    return store
