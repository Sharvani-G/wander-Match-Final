"""
Shared Declarative Base and Metadata Registry for WanderMatch models.
Pure declarative Base with zero side effects:
- Does NOT load environment files (.env / dotenv).
- Does NOT construct or bind database engines.
- Does NOT create connection pools or sessions.
- Ensures a single shared MetaData registry across production and isolated test fixtures.
"""
from sqlalchemy.orm import declarative_base

Base = declarative_base()

