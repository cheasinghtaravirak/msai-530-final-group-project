import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("forecasting", "0002_forecast_method_and_baseline"),
        ("replenishment", "0002_supplierterms_occurred_at"),
    ]

    operations = [
        migrations.AlterField(
            model_name="recommendation",
            name="run",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="recommendations",
                to="forecasting.forecastrun",
            ),
        ),
    ]
