# URL Shortener (Django + DRF)

A small, production-shaped URL shortener built for the "Number One" case study.

## Setup

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```
#### Install and config the PostgreSQL on Ubuntu Linux
```commandline
sudo apt update
sudo apt install postgresql

sudo -u postgres psql
CREATE DATABASE url_shortener
CREATE USER url_shortener_user WITH PASSWORD 'your_password'
GRANT ALL PRIVILEGES ON DATABASE url_shortener TO url_shortener_user
GRANT USAGE, CREATE ON SCHEMA public TO url_shortener_user;
ALTER DATABASE url_shortener OWNER TO url_shortener_user;
ALTER USER url_shortener_user CREATEDB;
```

### Run the project
```commandline
python manage.py migrate
python manage.py runserver
```

By default it runs on Django's in-memory cache and SQLite so it works
out of the box with zero external services. For a real deployment,
set environment variables to point at real infrastructure:

```bash
export USE_REDIS=true
export REDIS_URL=redis://localhost:6379/1
```

(Swap `DATABASES` in `config/settings.py` to Postgres for production —
SQLite is fine for local dev/tests but not for concurrent writes.)

## API

**Shorten a URL**
```bash
curl -X POST http://localhost:8000/api/shorten/ \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/a/very/long/path?x=1"}'
```
```json
{
  "short_code": "G60lr",
  "original_url": "https://example.com/a/very/long/path?x=1",
  "short_url": "http://localhost:8000/G60lr",
  "created_at": "2026-08-30T12:00:00Z"
}
```

**Use the short URL**
```bash
curl -i http://localhost:8000/G60lr/
# HTTP/1.1 302 Found
# Location: https://example.com/a/very/long/path?x=1
```

## Tests

```bash
python manage.py test shortener -v 2
```

14 tests covering: successful shortening, invalid/missing URL input
(400), successful redirect (302), unknown code (404), click counting,
cache-hit path skipping the DB, base62 encode/decode round trip, and
the obfuscation layer (lossless round-trip, no collisions across a
large sample, and proof that consecutive ids don't yield ordered
output).

## Design Justification

**Why Django + DRF, not raw FastAPI (which the brief allowed as an
alternative)?** The brief explicitly says "free to choose any other
Python framework." Django was chosen here to show it fits the same
job just as cleanly: DRF's `APIView` + serializers give the same
request validation and structured responses FastAPI + Pydantic would,
and Django's ORM + migrations + admin give a complete, batteries-included
path to the "admin reports" bonus requirement for free (`admin.py`).

**Short code generation — obfuscated base62(primary key), not a raw
sequential encoding, and not a random string either.** This is the one
decision worth defending hardest in the interview. Two naive options
and why neither was used on its own:

- *Random 5-char code, checked for uniqueness on insert.* Needs a
  collision-retry loop. As the table fills toward the 62⁵ ≈ 916M
  capacity ceiling, collision probability climbs (birthday paradox)
  and retries become expensive and unpredictable.
- *Plain base62(primary key).* Unique by construction (no retries at
  all — the DB's own sequence guarantees it), but the codes come out
  sequential: `/1/`, `/2/`, `/3/`... Anyone can crawl the entire table
  by incrementing a code in the URL. Not acceptable for anything
  public-facing.

**What's actually implemented:** the primary key is run through a
keyed, reversible permutation (`utils.obfuscate_id`) before being
base62-encoded — a small 4-round Feistel network (the same family of
construction DES/Blowfish use internally) combined with "cycle-walking"
(Black & Rogaway, 2002) to keep the output inside the exact `[0, 62⁵)`
range a Feistel network doesn't naturally produce on its own. This
gets both properties at once:

- Still a true bijection, so still zero collision risk and a single
  DB write per shorten — same O(1) creation cost as plain
  base62(pk).
- The permutation is keyed off Django's `SECRET_KEY`, so without that
  key the codes are not predictable or invertible back to "which id" /
  "how many URLs exist" — consecutive creates produce unrelated-looking
  codes (verified in `tests.py`, e.g. ids 1-5 map to `G60lr`, `IKtsg`,
  `rUmTo`, `UEypi`, `VcIop`).
- `deobfuscate_id` isn't needed on the read/redirect path at all —
  lookups go by the stored `short_code` string directly — so this
  costs nothing on the hot path; the ~7µs permutation only runs once,
  at creation time.

Caveat worth stating out loud in the interview: this is *obfuscation*
via a keyed permutation, not authenticated cryptographic security. If
`SECRET_KEY` ever leaks, codes become invertible. That's an accepted
trade-off for a URL shortener (the codes were never meant to be secret
tokens, just non-enumerable), and it's the same trust boundary Django
already relies on `SECRET_KEY` for (sessions, CSRF, password reset
tokens) — so it introduces no new secret to manage.

`MAX_ID` in `models.py` guards the capacity boundary explicitly: once
the auto-increment ID would no longer fit in a 5-character code, row
creation fails loudly instead of silently truncating or colliding.
Reaching that ceiling in a real system means a scheme migration (wider
alphabet or longer codes), not a workaround baked into this code.

**Data storage — relational DB (SQLite for dev, Postgres in prod) plus
Redis cache, not a plain key-value store.** The workload is extremely
read-heavy (every click is a read) and writes are rare by comparison
(one write per shorten). That shape is exactly what a read-through
cache in front of a relational table is good at:

- The DB is the single source of truth and gives us `UNIQUE` on
  `short_code` (integrity guaranteed at the storage layer, not just in
  application code) plus an index for O(1) lookups even before caching.
- Redis absorbs the hot path: a redirect become a single `GET` against
  Redis with no DB round trip at all. Cache entries have no TTL (a URL
  lives "forever" per the spec) and rely on Redis's `allkeys-lru`
  eviction under memory pressure — the DB re-populates any evicted key
  on the next miss, so nothing needs manual invalidation.
- `click_count` is updated with an atomic `F()` expression
  (`UPDATE ... SET click_count = click_count + 1`), so concurrent
  clicks on the same code never race or lose an increment.

**Scalability path beyond this exercise.** The pieces here are the
ones that generalize:
- Horizontal scaling: the app is stateless (no server-side sessions
  used), so add app servers behind a load balancer freely; Redis and
  Postgres scale independently behind it.
- The redirect path is already decoupled from the DB via cache, which
  is the read path that will dominate traffic at real scale (far more
  clicks than shortens).
- If write volume ever became the bottleneck (not expected here — one
  write per shorten), the next step would be moving `click_count`
  updates onto an async queue (Celery/Kafka) so the redirect response
  never waits on that write at all — the redirect already returns
  before that would matter, so this is a pure future optimization, not
  a current gap.

**Error handling.** Input is validated by a DRF serializer before
anything touches the DB (`ShortenRequestSerializer` — malformed or
missing URLs return `400` with a clear error body). Unknown short
codes return `404` via `get_object_or_404`, not a 500 or a redirect to
nowhere. Model-level `save()` guards the base62 capacity boundary.
