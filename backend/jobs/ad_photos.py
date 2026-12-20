"""Read shared product photos with the colour picks of one ad."""

from django.db.models import Case, QuerySet, Value, When

from .models import Job, PhotoInAd


def photos_for_ad(job: Job) -> QuerySet[PhotoInAd]:
    return job.product.photos.filter(from_customer=False).annotate(
        shows_product_colour=Case(
            When(position__in=job.colour_photo_positions, then=Value(True)),
            default=Value(False),
        )
    )
