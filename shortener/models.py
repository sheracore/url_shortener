from django.db import models
from django.core.exceptions import ValidationError

from .utils import BASE, encode_base62, obfuscate_id

SHORT_CODE_MAX_LENGTH = 5

# Hard capacity ceiling given a 5-character base62 code: 62**5.
# Once the auto-increment id would produce a code longer than 5
# characters, we refuse to create new rows rather than silently
# truncating or colliding. See README "Design Justification" for how
# this is handled operationally (sharding / migrating the scheme).
MAX_ID = BASE ** SHORT_CODE_MAX_LENGTH - 1  # 916,132,831


class ShortURL(models.Model):
    """
    A single shortened URL.

    Design choice: the short_code is derived deterministically from the
    row's primary key, but is NOT a plain base62 encoding of it — that
    would make codes sequential and trivially enumerable (visit /1/,
    /2/, /3/... and you've crawled every link in the system).

    Instead, the id is first run through a keyed, reversible permutation
    (see utils.obfuscate_id) before being base62-encoded. That keeps
    the properties we want from a pk-derived scheme:

    - No collision-retry loop needed. A random 5-char code needs a
      uniqueness check — insert, catch a collision, retry — and that
      retry rate climbs as the table fills toward the 62⁵ ≈ 916M
      capacity ceiling (birthday paradox). A permuted-pk code is
      unique by construction: one write, always.
    - The primary key sequence is already a strongly consistent,
      centrally-coordinated counter at the database level (a real SQL
      sequence), so global uniqueness comes for free instead of
      building and operating a separate counter service.

    ...while removing the weakness of a raw sequential encoding: the
    permutation is keyed off Django's SECRET_KEY, so without that key
    the mapping from short_code back to "which id / how many URLs
    exist" is not recoverable, and consecutive creates do not produce
    visibly related codes.
    """

    id = models.BigAutoField(primary_key=True)
    original_url = models.URLField(max_length=2048)
    short_code = models.CharField(
        max_length=SHORT_CODE_MAX_LENGTH,
        unique=True,
        db_index=True,
        editable=False,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # Kept for the optional "admin report" style use case; updated
    # off the hot path (see views.py) so redirects stay fast.
    click_count = models.PositiveBigIntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(fields=["short_code"]),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.short_code} -> {self.original_url}"

    def save(self, *args, **kwargs):
        # First save: get a primary key from the DB sequence.
        is_new = self._state.adding
        super().save(*args, **kwargs)

        if is_new and not self.short_code:
            if self.id > MAX_ID:
                # Capacity exhausted for a 5-character code. Roll back
                # by deleting the row we just inserted and fail loudly
                # rather than persisting an inconsistent record.
                self.delete()
                raise ValidationError(
                    "Short code capacity exhausted for the configured "
                    "5-character limit."
                )
            self.short_code = encode_base62(obfuscate_id(self.id, MAX_ID))
            # Second, targeted write — only touches this one column,
            # so it's cheap and doesn't re-trigger this branch.
            super().save(update_fields=["short_code"])
