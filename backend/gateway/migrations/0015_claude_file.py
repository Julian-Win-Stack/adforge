from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('gateway', '0014_modelcall_started'),
    ]

    operations = [
        migrations.CreateModel(
            name='ClaudeFile',
            fields=[
                ('key', models.CharField(max_length=500, primary_key=True, serialize=False)),
                ('file_id', models.CharField(max_length=255)),
            ],
        ),
    ]
