#!/bin/bash
# Runs on the instance as root, through Session Manager's Run Command (see deploy.sh).
# Safe to run again: it installs the new code and keeps the passwords, documents and database.
#   install.sh BUCKET SITE [production|demo]
set -euo pipefail
BUCKET=$1 SITE=$2 MODE=${3:-production} APP=/opt/capcheck
export DEBIAN_FRONTEND=noninteractive AWS_DEFAULT_REGION=${AWS_DEFAULT_REGION:-ap-south-1}

cloud-init status --wait >/dev/null || true
if ! command -v docker >/dev/null; then
  apt-get -o DPkg::Lock::Timeout=300 update -qq >/dev/null
  apt-get -o DPkg::Lock::Timeout=300 install -yqq docker.io docker-compose-v2 docker-buildx >/dev/null
fi
command -v aws >/dev/null || snap install aws-cli --classic
if [ ! -f /swapfile ]; then
  fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo "/swapfile none swap sw 0 0" >> /etc/fstab
fi

mkdir -p "$APP" && cd "$APP"
aws s3 cp --quiet "s3://$BUCKET/capcheck.tgz" /tmp/capcheck.tgz
tar xzf /tmp/capcheck.tgz -C "$APP" && rm /tmp/capcheck.tgz

umask 077
if [ ! -f .env ]; then  # passwords are made here and never leave the instance
  DB=$(openssl rand -hex 24)
  sed -e "s/change-me/$DB/g" -e "s/^CAPCHECK_SESSION_SECRET=.*/CAPCHECK_SESSION_SECRET=$(openssl rand -hex 32)/" .env.example | tr -d "\r" > .env
fi
set_env() { sed -i "/^$1=/d" .env; printf '%s=%s\n' "$1" "$2" >> .env; }
set_env CAPCHECK_SITE "$SITE"
# A demonstration site lets visitors open the two accounts without a password; a real one never does.
set_env CAPCHECK_ENV "$MODE"
if [ "$MODE" = demo ]; then set_env CAPCHECK_DEMO_USERS maker.1,checker.1; else set_env CAPCHECK_DEMO_USERS ""; fi
set_env CAPCHECK_STORAGE_BACKEND local
set_env CAPCHECK_S3_KMS_KEY_ID ""
# The AI key is optional: without it every figure is still read, and the note shows RHP passages.
if KEY=$(aws ssm get-parameter --name /capcheck/openai-api-key --with-decryption --query Parameter.Value --output text 2>/dev/null); then
  set_env CAPCHECK_OPENAI_API_KEY "$KEY"; set_env CAPCHECK_AI_MODE remote
else
  set_env CAPCHECK_OPENAI_API_KEY ""; set_env CAPCHECK_AI_MODE deterministic_only
fi
unset KEY

docker compose --profile tools build --quiet  # the profile adds the account tool
mkdir -p local/users && chmod 755 "$APP" && chown 10001 local local/users
for who in maker.1:maker checker.1:checker; do
  name=${who%%:*} role=${who##*:}
  if ! grep -q "\"$name\"" local/users/users.json 2>/dev/null; then
    PW=$(openssl rand -base64 18 | tr '+/' 'xy')
    aws ssm put-parameter --name "/capcheck/password/$name" --type SecureString --overwrite --value "$PW" >/dev/null
    printf '%s\n%s\n' "$PW" "$PW" | docker compose run --rm -T --no-deps manage python -m capcheck.auth add-user "$name" "$role" >/tmp/add-user.log 2>&1 \
      || { echo "could not create $name"; tail -15 /tmp/add-user.log; exit 1; }
    unset PW
  fi
done
docker compose up -d --remove-orphans
for _ in $(seq 1 120); do
  curl -fsS --max-time 5 "https://$SITE/health" >/dev/null 2>&1 && { echo "ready: https://$SITE"; docker compose ps --format '{{.Service}} {{.Status}}'; exit 0; }
  sleep 5
done
echo "not healthy after 10 minutes"; docker compose ps -a --format '{{.Service}} {{.Status}}'; docker compose logs --tail 30 caddy api; exit 1
