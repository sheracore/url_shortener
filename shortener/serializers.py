from rest_framework import serializers

from .models import ShortURL


class ShortenRequestSerializer(serializers.Serializer):
    """Validates the incoming payload for POST /api/shorten/.

    Using DRF's URLField gives us scheme + format validation for free
    (rejects things like 'not a url', requires http/https, enforces a
    sane max length) before we ever touch the database.
    """

    url = serializers.URLField(max_length=2048)


class ShortURLSerializer(serializers.ModelSerializer):
    short_url = serializers.SerializerMethodField()

    class Meta:
        model = ShortURL
        fields = ["short_code", "original_url", "short_url", "created_at"]
        read_only_fields = fields

    def get_short_url(self, obj: ShortURL) -> str:
        request = self.context.get("request")
        path = f"/{obj.short_code}"
        if request is not None:
            return request.build_absolute_uri(path)
        return path
