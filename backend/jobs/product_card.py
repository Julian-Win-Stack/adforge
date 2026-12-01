"""Keep the product facts supplied by the existing plan tools on their shared record."""

from .models import Job


def keep_card(
    job: Job,
    *,
    name: str,
    brand: str | None = None,
    real_size: str | None = None,
    real_size_estimated: bool | None = None,
    behaviour: str | None = None,
) -> None:
    """Keep the facts this plan supplies, leaving any other card lines as they were."""
    product = job.product
    supplied = {
        "product_name": name,
        "brand": brand,
        "real_size": real_size,
        "real_size_estimated": real_size_estimated,
        "product_behaviour": behaviour,
    }
    changed = [field for field, value in supplied.items() if value is not None]
    for field in changed:
        setattr(product, field, supplied[field])
    product.save(update_fields=changed)
