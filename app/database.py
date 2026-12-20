"""Engine and session factory. create_engine does not connect until first use.

The transaction helper and now() arrive in Step 4 with the engine service.
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import DATABASE_URL

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
