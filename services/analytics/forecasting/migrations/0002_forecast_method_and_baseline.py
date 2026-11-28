from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("forecasting", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="forecastrun",
            name="baseline_wape",
            field=models.DecimalField(blank=True, decimal_places=4, max_digits=7, null=True),
        ),
        migrations.AddField(
            model_name="demandforecast",
            name="method",
            field=models.CharField(
                choices=[("WEEKDAY_AVG", "Weekday Avg"), ("HOLT_WINTERS", "Holt Winters"), ("FALLBACK", "Fallback")],
                default="FALLBACK",
                max_length=12,
            ),
            preserve_default=False,
        ),
    ]
