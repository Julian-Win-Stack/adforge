import pytest
from pydantic import TypeAdapter, ValidationError

from jobs import product_options
from jobs.models import Job, Product


def test_numbered_options_keep_the_page_name_including_older_paid_labels() -> None:
    job = Job(product=Product(product_options=['16" Snake Chain', "1"]))
    option = TypeAdapter(product_options.answer(job))

    assert option.validate_python(1) == '16" Snake Chain'
    assert option.validate_python('16" Snake Chain') == '16" Snake Chain'
    assert option.validate_python("1") == "1"
    assert product_options.kept_as(option.validate_python(0), job.product.product_options) == ""
    with pytest.raises(ValidationError):
        option.validate_python(3)
    with pytest.raises(ValueError):
        product_options.kept_as("A different chain", job.product.product_options)
