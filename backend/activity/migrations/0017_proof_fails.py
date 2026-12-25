from django.db import migrations


def fail(apps, schema_editor):
    raise RuntimeError("proof: this database change fails halfway")


class Migration(migrations.Migration):
    dependencies = [("activity", "0016_proof_c")]
    operations = [migrations.RunPython(fail, migrations.RunPython.noop)]
