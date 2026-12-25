from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("activity", "0014_proof_a")]
    operations = [migrations.AddField("visit", "proof_b", models.CharField(max_length=20, null=True))]
