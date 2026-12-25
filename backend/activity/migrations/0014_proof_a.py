from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("activity", "0013_shared_answer_own_words")]
    operations = [migrations.AddField("visit", "proof_a", models.CharField(max_length=20, null=True))]
