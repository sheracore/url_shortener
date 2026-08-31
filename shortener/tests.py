from unittest.mock import patch

from django.core.cache import cache
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from .models import ShortURL
from .utils import encode_base62


class ShortenEndpointTests(APITestCase):
    """POST /api/shorten/"""

    def setUp(self):
        cache.clear()

    def test_shorten_returns_a_working_short_code(self):
        """Core requirement #1: take a long URL, get back a short one."""
        long_url = "https://example.com/some/very/long/path?with=query&params=true"

        response = self.client.post(
            reverse("shortener:shorten"), {"url": long_url}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertLessEqual(len(response.data["short_code"]), 5)
        self.assertEqual(response.data["original_url"], long_url)
        self.assertTrue(
            ShortURL.objects.filter(
                short_code=response.data["short_code"], original_url=long_url
            ).exists()
        )

    def test_invalid_url_is_rejected(self):
        """Error handling: garbage input should never reach the DB."""
        response = self.client.post(
            reverse("shortener:shorten"), {"url": "not-a-url"}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(ShortURL.objects.count(), 0)

    def test_missing_url_field_is_rejected(self):
        response = self.client.post(reverse("shortener:shorten"), {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_same_long_url_can_be_shortened_twice(self):
        """Each call creates its own row/code — no implicit dedup, matching
        the spec's silence on uniqueness of the *input* URL."""
        long_url = "https://example.com/page"
        first = self.client.post(reverse("shortener:shorten"), {"url": long_url}, format="json")
        second = self.client.post(reverse("shortener:shorten"), {"url": long_url}, format="json")

        self.assertNotEqual(first.data["short_code"], second.data["short_code"])


class RedirectEndpointTests(APITestCase):
    """GET /<short_code>/"""

    def setUp(self):
        cache.clear()
        self.long_url = "https://example.com/target/page"
        self.short_url = ShortURL.objects.create(original_url=self.long_url)

    def test_redirect_to_original_url(self):
        """Core requirement #2: visiting the short code redirects you to
        the original URL."""
        response = self.client.get(f"/{self.short_url.short_code}/")

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertEqual(response.url, self.long_url)

    def test_unknown_short_code_returns_404(self):
        response = self.client.get("/zzzzz/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_click_count_increments_on_redirect(self):
        self.client.get(f"/{self.short_url.short_code}/")
        self.client.get(f"/{self.short_url.short_code}/")

        self.short_url.refresh_from_db()
        self.assertEqual(self.short_url.click_count, 2)

    def test_redirect_served_from_cache_on_second_hit(self):
        """Performance requirement: a repeat visit shouldn't need a DB
        lookup for the original_url — it should come straight from cache."""
        self.client.get(f"/{self.short_url.short_code}/")  # warms cache (miss)

        with patch(
            "shortener.views.get_object_or_404", wraps=None
        ) as mocked_lookup:
            self.client.get(f"/{self.short_url.short_code}/")  # should be a hit
            mocked_lookup.assert_not_called()


class Base62UtilTests(APITestCase):
    def test_round_trip_encoding(self):
        from .utils import decode_base62

        for value in [0, 1, 61, 62, 123456, 916132831]:
            self.assertEqual(decode_base62(encode_base62(value)), value)

    def test_zero_encodes_to_single_char(self):
        self.assertEqual(encode_base62(0), "0")


class ObfuscationTests(APITestCase):
    """Proves the id -> short_code mapping is non-sequential but still
    a lossless, collision-free bijection."""

    def setUp(self):
        from .models import MAX_ID

        self.max_id = MAX_ID

    def test_round_trip_is_lossless(self):
        from .utils import deobfuscate_id, obfuscate_id

        for original in [0, 1, 2, 3, 1000, 999999, self.max_id]:
            obfuscated = obfuscate_id(original, self.max_id)
            self.assertEqual(deobfuscate_id(obfuscated, self.max_id), original)

    def test_consecutive_ids_do_not_produce_consecutive_or_ordered_output(self):
        from .utils import obfuscate_id

        outputs = [obfuscate_id(i, self.max_id) for i in range(1, 21)]

        # Not sequential / not offset-by-a-constant.
        diffs = {b - a for a, b in zip(outputs, outputs[1:])}
        self.assertGreater(len(diffs), 1)
        # Not simply sorted in id order either.
        self.assertNotEqual(outputs, sorted(outputs))

    def test_mapping_has_no_collisions_across_a_sample(self):
        """A real collision here would mean two different ids resolving
        to the same short_code — this must never happen."""
        from .utils import obfuscate_id

        sample_ids = list(range(0, 5000)) + [self.max_id - i for i in range(200)]
        outputs = [obfuscate_id(i, self.max_id) for i in sample_ids]

        self.assertEqual(len(outputs), len(set(outputs)))

    def test_short_codes_created_via_the_model_are_not_sequential(self):
        """End-to-end: creating URLs back-to-back through the real model
        should not yield /1/, /2/, /3/... style codes."""
        codes = [ShortURL.objects.create(original_url=f"https://example.com/{i}").short_code
                 for i in range(5)]

        self.assertNotEqual(codes, sorted(codes))
        self.assertEqual(len(codes), len(set(codes)))

