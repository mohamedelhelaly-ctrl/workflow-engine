#!/bin/sh
set -e
# Step 1 adds `alembic upgrade head` here.
exec "$@"
