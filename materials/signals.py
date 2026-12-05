from django.db.models.signals import post_save
from django.dispatch import receiver

from materials.models import MaterialVariant
from materials.tasks import send_material_stock_alert_task
from utils.core.core import InventoryUtils


@receiver(post_save, sender=MaterialVariant)
def material_stock_alert_handler(sender, instance, created, **kwargs):
    InventoryUtils.dispatch_stock_threshold_alert(
        instance, created, send_material_stock_alert_task
    )
