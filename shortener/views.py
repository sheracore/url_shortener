from django.core.cache import cache
from django.db.models import F
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import ShortURL
from .serializers import ShortenRequestSerializer, ShortURLSerializer

# No TTL: a URL is meant to live "forever" per the spec, and the cache
# is not the source of truth — the DB is. If Redis evicts an entry
# under memory pressure (configure maxmemory-policy=allkeys-lru in
# production), the next request is just a cache miss that reloads
# from the DB and repopulates the cache. That's a cheap, self-healing
# design that avoids ever needing to invalidate anything by hand.
CACHE_TIMEOUT = None
CACHE_KEY_PREFIX = "shorturl"


def _cache_key(code: str) -> str:
    return f"{CACHE_KEY_PREFIX}:{code}"


class ShortenView(APIView):
    """POST /api/shorten/  {"url": "https://example.com/very/long/path"}

    Returns the created short code and the fully-qualified short URL.
    """

    def post(self, request):
        request_serializer = ShortenRequestSerializer(data=request.data)
        request_serializer.is_valid(raise_exception=True)

        short_url = ShortURL.objects.create(
            original_url=request_serializer.validated_data["url"]
        )

        # Warm the cache immediately so the very first redirect is
        # already a cache hit instead of forcing one guaranteed DB read.
        cache.set(_cache_key(short_url.short_code), short_url.original_url, CACHE_TIMEOUT)

        response_serializer = ShortURLSerializer(short_url, context={"request": request})
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)


class RedirectView(APIView):
    """GET /<code>/  -> 302 redirect to the original URL.

    Read path is optimized for the common case (cache hit): one Redis
    GET, no DB round trip. On a miss we fall back to the DB, which also
    validates the code actually exists (404 otherwise) and repopulates
    the cache for next time.
    """

    def get(self, request, short_code: str):
        original_url = cache.get(_cache_key(short_code))

        if original_url is None:
            short_url = get_object_or_404(ShortURL, short_code=short_code)
            original_url = short_url.original_url
            cache.set(_cache_key(short_code), original_url, CACHE_TIMEOUT)
            # Atomic, single UPDATE — avoids a read-modify-write race
            # between concurrent requests hitting the same code.
            ShortURL.objects.filter(pk=short_url.pk).update(
                click_count=F("click_count") + 1
            )
        else:
            # Cache hit: still track clicks, but off the hot path in
            # spirit — this single UPDATE is index-only and cheap. At
            # very high volume this is the first thing to move to an
            # async queue (Celery/Kafka) so the redirect never waits
            # on it at all.
            ShortURL.objects.filter(short_code=short_code).update(
                click_count=F("click_count") + 1
            )

        return HttpResponseRedirect(original_url)
