from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("activity", "0015_proof_b")]
    operations = [migrations.RemoveField("visit", "proof_a")]
