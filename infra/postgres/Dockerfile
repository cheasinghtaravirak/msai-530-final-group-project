# Postgres with the one-database-per-service setup built in, so it also runs where repo files
# cannot be mounted (Railway). init.sh runs once, on an empty data directory.
FROM postgres:16-alpine
COPY init.sh /docker-entrypoint-initdb.d/init.sh
