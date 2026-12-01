# Simon Willison's Blog

Django 6.0 web application for https://simonwillison.net/

## Running Tests

This project uses Django's built-in test framework with PostgreSQL.

### Prerequisites

1. Python 3.13 (pinned in `.python-version`; uv installs it automatically)
2. PostgreSQL database running
3. Dependencies installed: `uv sync --locked`

### Dependencies

Dependencies are managed with uv: they are declared in `pyproject.toml` and
pinned in `uv.lock`. Heroku installs them with
`uv sync --locked --no-default-groups`, so test-only packages belong in the
`dev` dependency group (`uv add --dev <package>`). Add runtime packages with
`uv add <package>` and commit both `pyproject.toml` and `uv.lock`. Do not add
a `requirements.txt`: the Heroku build fails if both are present.

```bash
# Create .venv and install everything, including the dev group
uv sync --locked

# Run commands in that environment
uv run ./manage.py test
```

### Database Setup

Set the `DATABASE_URL` environment variable:

```bash
export DATABASE_URL=postgres://postgres:@localhost/test_db
```

Run migrations before testing:

```bash
python manage.py migrate --noinput
```

### Running Tests

Run all tests:

```bash
python manage.py test
```

Run tests with verbose output:

```bash
python manage.py test -v3
```

Run tests for a specific app:

```bash
python manage.py test blog
python manage.py test feedstats
python manage.py test monthly
```

Run a specific test class or method:

```bash
python manage.py test blog.tests.BlogTests
python manage.py test blog.tests.BlogTests.test_homepage
```

## Project Structure

- `blog/` - Main blog app (entries, blogmarks, quotations, notes, tags)
- `monthly/` - Newsletter functionality
- `feedstats/` - Feed subscriber statistics
- `redirects/` - URL redirect handling
- `config/` - Django settings and URL configuration
- `templates/` - HTML templates
- `static/` - Static assets

## Test Data

Tests use `factory-boy` for generating test data. Factories are defined in `blog/factories.py`.
