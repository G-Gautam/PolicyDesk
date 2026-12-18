#!/bin/sh
# Builds and starts the policy desk in Docker, then creates your owner login the first time.
set -e
cd "$(dirname "$0")"
docker info >/dev/null 2>&1 || { echo "Docker isn't running. Open Docker Desktop, wait for it to start, then run this again."; exit 1; }
echo "Building and starting (the first build takes a few minutes)..."
docker compose up -d --build
printf "Waiting for the app"
i=0
until curl -s -o /dev/null http://localhost:8000/accounts/login/; do
  i=$((i+1)); [ $i -gt 60 ] && { echo; echo "It didn't start. Recent log:"; docker compose logs --tail 40 web; exit 1; }
  printf "."; sleep 2
done
echo " up."
if [ "$(docker compose exec -T web python manage.py shell -c 'from django.contrib.auth.models import User; print(User.objects.filter(is_superuser=True).exists())')" = "False" ]; then
  echo "Create your owner login:"
  docker compose exec web python manage.py createsuperuser
fi
echo "Open http://localhost:8000"
