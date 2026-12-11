# Project repair notes

## Fixed
- Docker Compose build paths now resolve: `ravayat-api/` and `audio-ingest/` are under this deployment directory.
- Added `ravayat-api/requirements.txt` from the Python imports used by the API.
- Updated `manage.py` to locate API modules from its own directory, independent of the shell working directory.
- Kept the original uploaded source directories at the archive root for comparison.

## Database schema supplied and integrated
- Added `ravayat-api/schema.sql` using the schema supplied by the project owner.
- Removed the repeated duplicate block from the supplied SQL.
- Added a composite relationship ensuring a voice can only select a take belonging to that voice.
- Added a foreign key ensuring the selected take revision exists.
- Made `idempotency.actor`, `route`, and `key` non-null because the API always writes all three and relies on them as the idempotency key.

## Verification still required
The schema has been checked against the API's referenced table and column names, and Python files pass syntax compilation. A live PostgreSQL migration, Docker image build, and integration test run require a configured Docker/PostgreSQL environment and project secrets; these have not been represented as completed. Back up any existing database before applying schema changes.
