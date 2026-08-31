from django.urls import path

from .views import RedirectView, ShortenView

app_name = "shortener"

urlpatterns = [
    path("api/shorten/", ShortenView.as_view(), name="shorten"),
    # Kept separate from /api/ so short links stay as short as possible
    # for end users (no /api/ prefix in the shareable URL).
    path("<str:short_code>/", RedirectView.as_view(), name="redirect"),
]
