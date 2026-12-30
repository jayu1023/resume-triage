#!/bin/sh
# Create .env, or add secrets that are missing from it. Never changes a value that is already set.
set -eu
cd "$(dirname "$0")/.."
umask 077
[ -e .env ] || cp .env.example .env
chmod 600 .env

add() {
    grep -q "^$1=." .env && return
    grep -v "^$1=" .env > .env.new || true
    printf '%s=%s\n' "$1" "$2" >> .env.new
    mv .env.new .env
    echo "added $1"
}
# A Fernet key is 32 random bytes in URL-safe base64.
add ENCRYPTION_KEY "$(openssl rand -base64 32 | tr '+/' '-_')"
add RECRUITER_TOKEN "$(openssl rand -hex 16)"
echo ".env is ready"
