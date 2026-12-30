#!/bin/sh
# Create .env with a fresh encryption key. Never overwrites an existing .env.
set -eu
cd "$(dirname "$0")/.."
if [ -e .env ]; then
    echo ".env already exists, leaving it unchanged"
    exit 0
fi
umask 077
# A Fernet key is 32 random bytes in URL-safe base64.
key=$(openssl rand -base64 32 | tr '+/' '-_')
sed "s|^ENCRYPTION_KEY=.*|ENCRYPTION_KEY=$key|" .env.example > .env
echo "created .env"
