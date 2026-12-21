from django.conf import settings
from django.db import migrations, models

# What every account had before ticket #1988: 3 free ads, plus any staff added.
OLD_FREE_ADS = 3


def keep_what_they_had(apps, schema_editor):
    """Every account that is not staff when this runs keeps 3 free ads plus those staff added
    (Julian, Dec 21 2026: "old shops keep 3"); accounts made later start with 1. A money stop
    email keeps the ceiling it was sent for."""
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    AdAllowance = apps.get_model("accounts", "AdAllowance")
    MoneyStopMail = apps.get_model("accounts", "MoneyStopMail")
    for allowance in AdAllowance.objects.all():
        allowance.free_ads = OLD_FREE_ADS + allowance.added
        allowance.save(update_fields=["free_ads"])
    have = set(AdAllowance.objects.values_list("user_id", flat=True))
    AdAllowance.objects.bulk_create(
        AdAllowance(user_id=pk, added=0, free_ads=OLD_FREE_ADS)
        for pk in User.objects.filter(is_staff=False).values_list("pk", flat=True)
        if pk not in have
    )
    for mail in MoneyStopMail.objects.all():
        mail.for_free_ads = OLD_FREE_ADS + mail.for_added
        mail.save(update_fields=["for_free_ads"])


def back(apps, schema_editor):
    AdAllowance = apps.get_model("accounts", "AdAllowance")
    MoneyStopMail = apps.get_model("accounts", "MoneyStopMail")
    for allowance in AdAllowance.objects.all():
        allowance.added = max(0, (allowance.free_ads or 0) - OLD_FREE_ADS)
        allowance.save(update_fields=["added"])
    for mail in MoneyStopMail.objects.all():
        mail.for_added = max(0, (mail.for_free_ads or 0) - OLD_FREE_ADS)
        mail.save(update_fields=["for_added"])


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0011_offer_box_rows"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="adallowance",
            name="free_ads",
            field=models.PositiveIntegerField(null=True),
        ),
        migrations.AddField(
            model_name="moneystopmail",
            name="for_free_ads",
            field=models.PositiveIntegerField(null=True),
        ),
        migrations.RunPython(keep_what_they_had, back),
    ]
