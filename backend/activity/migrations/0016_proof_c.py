from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("activity", "0015_proof_b")]
    operations = [migrations.AddField("visit", "proof_c", models.CharField(max_length=20, null=True))]
