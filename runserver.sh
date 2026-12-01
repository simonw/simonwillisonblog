#!/bin/bash
# Development server using an editable checkout of s3-web-manager-django
# in place of the release pinned in uv.lock. --isolated keeps the pinned copy
# in .venv off sys.path, where it would otherwise win over the editable one.
DJANGO_DEBUG=1 \
  uv run --isolated --no-project \
    --with-requirements <(uv export --frozen --no-hashes --no-emit-package s3-web-manager-django) \
    --with-editable ~/dev/s3-web-manager-django \
    python ./manage.py runserver 0.0.0.0:8033
