from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("replenishment", "0003_recommendation_run_nullable"),
    ]

    operations = [
        migrations.AddField(
            model_name="recommendation",
            name="inputs",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
