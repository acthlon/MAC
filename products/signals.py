from django.db.models.signals import post_save
from django.dispatch import receiver

from products.models import ProductVariantSize
from products.tasks import send_product_stock_alert_task
from utils.core.core import InventoryUtils


@receiver(post_save, sender=ProductVariantSize)
def product_stock_alert_handler(sender, instance, created, **kwargs):
    InventoryUtils.dispatch_stock_threshold_alert(
        instance, created, send_product_stock_alert_task
    )
