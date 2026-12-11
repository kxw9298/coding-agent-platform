---
name: payments-db-migration
description: Write a safe Alembic migration for the payments database. Use whenever a change adds, renames or drops a column or table.
---

# Payments database migrations

The payments database is large and always on. Migrations must not lock hot
tables or break the running version of the service.

1. Generate the revision with `alembic revision -m "<what>"`. Never edit an
   existing revision.
2. Add columns as nullable, or with a server default. Backfill in batches in a
   separate data migration, never in the schema migration.
3. Never rename or drop a column in the same release that stops using it.
   Rename = add new column, dual-write, backfill, switch reads, drop later.
4. Create indexes with `postgresql_concurrently=True` inside
   `op.get_context().autocommit_block()`.
5. Write the `downgrade()` too, and run `alembic upgrade head` then
   `alembic downgrade -1` against the test database.
6. Mention in your summary which follow-up migrations are still needed.
