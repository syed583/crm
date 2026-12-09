"""Fill the new dated tables from what the old model knew: who referred each client and each IB's client."""

from django.db import migrations


def backfill(apps, schema_editor):
    Client = apps.get_model("clients", "Client")
    IBProfile = apps.get_model("ib", "IBProfile")
    IBAssignment = apps.get_model("ib", "IBAssignment")
    IBParentLink = apps.get_model("ib", "IBParentLink")
    for client in Client.objects.exclude(referred_by=None):
        IBAssignment.objects.get_or_create(client=client, ib_id=client.referred_by_id, defaults={"effective_from": client.created_at, "source": "referral"})
    for ib in IBProfile.objects.select_related("client"):
        parent_id = ib.client.referred_by_id
        if parent_id and parent_id != ib.pk:
            IBProfile.objects.filter(pk=ib.pk).update(parent_id=parent_id)
            IBParentLink.objects.get_or_create(ib=ib, parent_id=parent_id, defaults={"effective_from": ib.created_at})


class Migration(migrations.Migration):
    dependencies = [("ib", "0006_remove_ibplan_level2_percent_and_more"), ("clients", "0001_initial")]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
